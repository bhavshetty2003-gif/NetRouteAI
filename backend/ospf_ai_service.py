"""End-to-end OSPF vs AI comparison over the real running lab."""

from __future__ import annotations

import ipaddress
import math
import re
import time
from typing import Any

import networkx as nx

from ai_route_service import rank_paths
from lab_topology import discover_lab
from metrics_collector import (
    LabUnavailable,
    _client,
    _demux,
    _exec,
    measure_path,
    probe_interfaces,
    probe_ping,
    probe_traceroute,
)
from route_steer import steer_plan
from topology_identity import lab_signature


def lab_graph(lab: dict[str, Any]) -> nx.Graph:
    """Lab graph."""
    G = nx.Graph()
    for d in lab["devices"]:
        G.add_node(d["id"], type=d["type"])

    client = _client()
    costs = _interface_costs(client, lab)
    conditions = _link_conditions(lab)
    probes = _link_probes(lab, client, conditions)

    for link in lab["links"]:
        if link["kind"] != "transit":
            continue
        a, b = link["source"], link["target"]
        subnet = link.get("subnet")
        if not _link_ends_up(lab, a, b, subnet, conditions):
            continue
        cost = _ospf_cost(costs, lab, a, subnet)
        G.add_edge(
            a,
            b,
            cost=cost,
            **_link_shaped(
                lab, a, b, subnet, conditions, probes.get(frozenset((a, b))), client=client
            ),
            kind="transit",
        )

    lan_subnets = {
        l["network"]: l.get("subnet") for l in lab["links"] if l["kind"] == "lan"
    }
    for network, members in _lan_segments(lab).items():
        gateways = [m for m in members if G.nodes[m].get("type") == "router"]
        if not gateways:
            continue
        gateway = gateways[0]
        subnet = lan_subnets.get(network)
        for member in members:
            if member == gateway:
                continue
            if not _link_ends_up(lab, gateway, member, subnet, conditions):
                continue
            G.add_edge(
                gateway,
                member,
                cost=_ospf_cost(costs, lab, member, subnet),
                **_link_shaped(lab, gateway, member, subnet, conditions, client=client),
                kind="lan",
            )
    return G


def _lan_segments(lab: dict[str, Any]) -> dict[str, list[str]]:
    """Lan segments."""
    segments: dict[str, set[str]] = {}
    for link in lab["links"]:
        if link["kind"] == "lan":
            segments.setdefault(link["network"], set()).update(link["members"])
    return {net: sorted(members) for net, members in segments.items()}


def _interface_costs(client, lab: dict[str, Any]) -> dict[str, dict[str, int]]:
    """Interface costs."""
    costs: dict[str, dict[str, int]] = {}

    for device in lab["devices"]:
        if device["type"] != "router":
            continue
        container_name = device["container"]
        if container_name in costs:
            continue

        try:
            container = client.containers.get(container_name)
        except Exception:  # noqa: BLE001
            costs[container_name] = {}
            continue

        res = container.exec_run(["vtysh", "-c", "show running-config"], demux=True)
        out = _demux(res.output)

        per_iface: dict[str, int] = {}
        current: str | None = None
        for line in out.splitlines():
            stripped = line.strip()
            if stripped.startswith("interface "):
                current = stripped.split()[1]
            elif stripped in ("exit", "!"):
                current = None
            elif current and stripped.startswith("ip ospf cost "):
                try:
                    per_iface[current] = int(stripped.rsplit(" ", 1)[1])
                except ValueError:
                    pass
        costs[container_name] = per_iface

    return costs


def _ospf_cost(
    costs: dict[str, dict[str, int]], lab: dict[str, Any], a: str, subnet: str | None
) -> int | None:
    """Ospf cost."""
    device = next((d for d in lab["devices"] if d["id"] == a), None)
    if not device:
        return None

    iface = next(
        (name for name, addr in device["addresses"].items() if _in_subnet(addr, subnet)),
        None,
    )
    if not iface:
        return None

    return costs.get(device["container"], {}).get(iface)



_LINK_CONDITIONS_TTL = 5.0
_link_conditions_cache: dict[str, Any] = {"key": None, "at": 0.0, "value": {}}
_link_probe_cache: dict[str, Any] = {"key": None, "at": 0.0, "value": {}}


def invalidate_link_conditions() -> None:
    """Invalidate link conditions and link probes."""
    _link_conditions_cache["at"] = 0.0
    _link_probe_cache["at"] = 0.0


def _link_conditions(lab: dict[str, Any]) -> dict[str, dict[str, dict[str, Any]]]:
    """Link conditions."""
    key = lab_signature(lab)
    now = time.monotonic()
    cached = _link_conditions_cache
    if cached["key"] == key and now - cached["at"] < _LINK_CONDITIONS_TTL:
        return cached["value"]

    conditions: dict[str, dict[str, dict[str, Any]]] = {}
    for device in lab["devices"]:
        _, out = _exec(
            device["container"],
            ["sh", "-c", "ip -br link; echo ===TC===; tc qdisc show"],
            timeout=10,
        )
        if "===TC===" not in out:
            continue
        link_part, _, tc_part = out.partition("===TC===")
        conditions[device["id"]] = _parse_link_conditions(link_part, tc_part)

    cached.update(key=key, at=now, value=conditions)
    return conditions


def _parse_link_conditions(link_part: str, tc_part: str) -> dict[str, dict[str, Any]]:
    """Parse link conditions."""
    out: dict[str, dict[str, Any]] = {}
    for line in link_part.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name = parts[0].split("@", 1)[0]
        if not name or name[0].isdigit():
            continue  # not an `IFNAME STATE ...` row
        out[name] = {
            "up": parts[1] in ("UP", "UNKNOWN"),
            "delay_ms": 0.0,
            "loss_percent": 0.0,
            "rate_mbps": None,
        }

    for line in tc_part.splitlines():
        if not line.lstrip().startswith("qdisc"):
            continue
        dev = re.search(r"\bdev\s+(\S+)", line)
        if not dev:
            continue
        entry = out.setdefault(
            dev.group(1),
            {"up": True, "delay_ms": 0.0, "loss_percent": 0.0, "rate_mbps": None},
        )
        delay = re.search(r"\bdelay\s+([\d.]+)(ms|us|s)\b", line)
        if delay:
            value = float(delay.group(1))
            entry["delay_ms"] += (
                value
                if delay.group(2) == "ms"
                else value / 1000.0
                if delay.group(2) == "us"
                else value * 1000.0
            )
        loss = re.search(r"\bloss\s+([\d.]+)%", line)
        if loss:
            entry["loss_percent"] = max(entry["loss_percent"], float(loss.group(1)))
        rate = re.search(r"\brate\s+([\d.]+)(kbit|mbit|Mbit|gbit|Gbit|bit)\b", line)
        if rate:
            scale = {"bit": 1e-6, "kbit": 1e-3, "mbit": 1.0, "gbit": 1000.0}
            mbps = float(rate.group(1)) * scale[rate.group(2).lower()]
            entry["rate_mbps"] = (
                mbps if entry["rate_mbps"] is None else min(entry["rate_mbps"], mbps)
            )
    return out


def _link_iface(lab: dict[str, Any], device_id: str, subnet: str | None) -> str | None:
    """Link iface."""
    device = next((d for d in lab["devices"] if d["id"] == device_id), None)
    if not device:
        return None
    return next(
        (name for name, addr in device["addresses"].items() if _in_subnet(addr, subnet)),
        None,
    )


def _link_ends_up(
    lab: dict[str, Any],
    a: str,
    b: str,
    subnet: str | None,
    conditions: dict[str, Any],
) -> bool:
    """Link ends up."""
    for side in (a, b):
        iface = _link_iface(lab, side, subnet)
        if not iface:
            continue  # unresolvable: unknown, and unknown must not mean down
        entry = conditions.get(side, {}).get(iface)
        if entry and not entry["up"]:
            return False
    return True


def _link_probes(
    lab: dict[str, Any],
    client: Any,
    conditions: dict[str, Any],
) -> dict[frozenset[str], dict[str, float]]:
    """Measure RTT and loss on each transit link, cached per topology."""
    key = lab_signature(lab)
    now = time.monotonic()
    cached = _link_probe_cache
    if cached["key"] == key and now - cached["at"] < _LINK_CONDITIONS_TTL:
        return cached["value"]

    probes: dict[frozenset[str], dict[str, float]] = {}
    if client is not None:
        for link in lab["links"]:
            if link["kind"] != "transit":
                continue
            a, b = link["source"], link["target"]
            subnet = link.get("subnet")
            if not _link_ends_up(lab, a, b, subnet, conditions):
                continue
            targets = _link_endpoint_addresses(lab, a, b)
            source = lab["container_map"].get(a)
            if not targets or not source:
                continue
            try:
                ping = probe_ping(client, source, targets[0], count=5, interval=0.05)
            except LabUnavailable:
                continue
            entry: dict[str, float] = {}
            if ping.get("rtt_avg_ms") is not None:
                entry["latency_ms"] = max(0.01, float(ping["rtt_avg_ms"]))
            if ping.get("loss_percent") is not None:
                entry["loss_probability"] = round(float(ping["loss_percent"]) / 100.0, 6)
            if entry:
                probes[frozenset((a, b))] = entry

    cached.update(key=key, at=now, value=probes)
    return probes


def _link_shaped(
    lab: dict[str, Any],
    a: str,
    b: str,
    subnet: str | None,
    conditions: dict[str, Any],
    probe: dict[str, float] | None = None,
    client: Any = None,
) -> dict[str, float | None]:
    """Link metrics from live probes, configured impairments and kernel speed.

    A value that cannot be observed stays None. A configured tc delay/rate is
    not a measured RTT or a measured link speed, so it is never substituted
    for one.
    """
    loss_percent = 0.0
    has_configured_loss = False
    rate: float | None = None

    for side in (a, b):
        iface = _link_iface(lab, side, subnet)
        entry = conditions.get(side, {}).get(iface) if iface else None
        if not entry:
            continue
        configured_loss = float(entry["loss_percent"])
        if configured_loss > 0:
            has_configured_loss = True
            loss_percent = 100.0 * (
                1.0
                - (1.0 - loss_percent / 100.0)
                * (1.0 - configured_loss / 100.0)
            )
        if entry["rate_mbps"] is not None:
            side_rate = float(entry["rate_mbps"])
            rate = side_rate if rate is None else min(rate, side_rate)

    latency: float | None = (
        float(probe["latency_ms"])
        if probe and probe.get("latency_ms") is not None
        else None
    )

    loss_probability: float | None
    if probe and probe.get("loss_probability") is not None:
        loss_probability = float(probe["loss_probability"])
    elif has_configured_loss:
        loss_probability = round(loss_percent / 100.0, 6)
    else:
        loss_probability = None

    bandwidth = rate
    if bandwidth is None and client is not None:
        speeds: list[float] = []
        for side in (a, b):
            iface = _link_iface(lab, side, subnet)
            container = lab.get("container_map", {}).get(side)
            speed = link_speed_mbps(
                client, lab, {"container": container, "interface": iface}
            )
            if speed is not None:
                speeds.append(speed)
        if speeds:
            bandwidth = min(speeds)

    return {
        "bandwidth": bandwidth,
        "latency": None if latency is None else round(latency, 4),
        "loss_probability": loss_probability,
    }


def _ip_owner_index(lab: dict[str, Any]) -> dict[str, str]:
    """Ip owner index."""
    index: dict[str, str] = {}
    for device in lab["devices"]:
        for addr in device["addresses"].values():
            index[addr] = device["id"]
    return index


def real_ospf_path(
    lab: dict[str, Any],
    source: str,
    destination: str,
    target_ip: str | None = None,
    hops: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Real ospf path."""
    src_dev = next((d for d in lab["devices"] if d["id"] == source), None)
    dest_ip = target_ip or lab["ip_index"].get(destination)
    if not src_dev or not dest_ip:
        return {"path": [], "hops": [], "truncated": True, "method": "unavailable"}

    if hops is None:
        client = _client()
        trace = probe_traceroute(client, src_dev["container"], dest_ip)
        hops = trace.get("hops", [])
    owners = _ip_owner_index(lab)

    path = [source]
    reported: list[dict[str, Any]] = []
    truncated = False
    answered_any = False

    for hop in hops:
        hop_ip = hop.get("address")
        answered = hop_ip is not None
        answered_any = answered_any or answered

        device_id = (
            owners.get(hop_ip)
            if hop_ip and re.match(r"^\d+\.\d+\.\d+\.\d+$", hop_ip)
            else None
        )
        reported.append(
            {
                "hop": hop.get("hop"),
                "address": hop_ip,
                "device": device_id,
                "rtt_ms": hop.get("rtt_ms"),
            }
        )
        if device_id is None:
            if answered:
                truncated = True
        elif device_id != path[-1]:
            path.append(device_id)

    if not answered_any:
        return {
            "path": [],
            "hops": reported,
            "truncated": True,
            "method": "unreachable",
        }

    if path[-1] != destination:
        path.append(destination)

    return {
        "path": path,
        "hops": reported,
        "truncated": truncated,
        "method": "traceroute (live forwarding path)",
    }


def _path_ifaces(path: list[str], lab: dict) -> list[dict[str, str]]:
    """Path ifaces."""
    link_index = {
        frozenset((l["source"], l["target"])): l for l in lab["links"]
    }
    by_id = {d["id"]: d for d in lab["devices"]}

    out: list[dict[str, str]] = []
    for i in range(len(path) - 1):
        a, b = path[i], path[i + 1]

        link = link_index.get(frozenset((a, b)))
        if link is None:
            continue

        subnet = link.get("subnet")
        local = next(
            (
                (iface, addr)
                for iface, addr in by_id.get(a, {}).get("addresses", {}).items()
                if _in_subnet(addr, subnet)
            ),
            None,
        )
        if local is None:
            continue

        out.append(
            {
                "container": by_id[a]["container"],
                "interface": local[0],
                "from": a,
                "to": b,
                "local_ip": local[1],
                "subnet": subnet,
                "kind": link.get("kind", "transit"),
                "network": link.get("network", ""),
            }
        )
    return out


def _in_subnet(addr: str, subnet: str | None) -> bool:
    """In subnet."""
    if not addr or not subnet:
        return False
    try:
        return ipaddress.ip_address(addr) in ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        return False


def _target_addresses(lab: dict[str, Any], device_id: str) -> list[str]:
    """Target addresses."""
    device = next((d for d in lab["devices"] if d["id"] == device_id), None)
    if not device:
        return []
    addrs = list(device["addresses"].values())
    primary = lab["ip_index"].get(device_id)
    if primary in addrs:
        addrs.remove(primary)
        addrs.insert(0, primary)
    return addrs


def _link_endpoint_addresses(lab: dict[str, Any], a: str, b: str) -> list[str]:
    """Link endpoint addresses."""
    link = next(
        (
            l
            for l in lab["links"]
            if frozenset((l["source"], l["target"])) == frozenset((a, b))
        ),
        None,
    )
    if not link:
        return []
    return [addr for addr in _target_addresses(lab, b) if _in_subnet(addr, link.get("subnet"))]


def reachable_target_address(
    lab: dict[str, Any], source: str, destination: str
) -> str | None:
    """Reachable target address."""
    client = _client()
    src_dev = next((d for d in lab["devices"] if d["id"] == source), None)
    if not src_dev:
        return None

    for address in _target_addresses(lab, destination):
        try:
            attempt = probe_ping(
                client, src_dev["container"], address, count=1, interval=0.1
            )
        except LabUnavailable:
            return None
        if attempt["reachable"]:
            return address
    return None


def _measure_path_hops(path: list[str], lab: dict) -> dict[str, Any]:
    """Measure path hops."""
    if len(path) < 2:
        return {
            "segments": [],
            "total_latency_ms": None,
            "latency_margin_ms": None,
            "worst_segment_loss_percent": None,
            "measured_segments": 0,
            "reachable": False,
        }

    client = _client()
    segments: list[dict[str, Any]] = []
    total = 0.0
    reachable = True
    measured = 0

    for i in range(len(path) - 1):
        src, dst = path[i], path[i + 1]
        src_dev = next((d for d in lab["devices"] if d["id"] == src), None)
        if not src_dev:
            continue

        candidates = _link_endpoint_addresses(lab, src, dst) or _target_addresses(lab, dst)
        if not candidates:
            continue

        ping = None
        for candidate in candidates:
            try:
                attempt = probe_ping(
                    client, src_dev["container"], candidate, count=4, interval=0.15
                )
            except LabUnavailable:
                continue
            if ping is None:
                ping = attempt
            if attempt["reachable"]:
                ping = attempt
                break
        if ping is None:
            continue
        segments.append(
            {
                "from": src,
                "to": dst,
                "latency_ms": ping["rtt_avg_ms"],
                "jitter_ms": ping["jitter_ms"],
                "packet_loss_percent": ping["loss_percent"],
                "reachable": ping["reachable"],
                "command": ping["command"],
            }
        )
        if ping["rtt_avg_ms"] is not None:
            total += ping["rtt_avg_ms"]
            measured += 1
        if not ping["reachable"]:
            reachable = False

    losses = [
        s["packet_loss_percent"]
        for s in segments
        if s.get("packet_loss_percent") is not None
    ]

    variance = sum(
        s["jitter_ms"] ** 2
        for s in segments
        if s.get("jitter_ms") is not None
    )

    return {
        "segments": segments,
        "total_latency_ms": round(total, 4) if measured else None,
        "latency_margin_ms": round(math.sqrt(variance), 4) if measured else None,
        "worst_segment_loss_percent": max(losses) if losses else None,
        "measured_segments": measured,
        "reachable": reachable and measured > 0,
    }


def _link_metrics(path: list[str], lab: dict) -> list[dict[str, Any]]:
    """Link metrics."""
    client = _client()
    rows: list[dict[str, Any]] = []
    for hop in _path_ifaces(path, lab):
        try:
            data = probe_interfaces(client, hop["container"])
        except LabUnavailable:
            continue
        iface = next(
            (i for i in data["interfaces"] if i["name"] == hop["interface"]), None
        )
        queue = data["queues"].get(hop["interface"], {})
        rows.append(
            {
                **hop,
                "state": iface["state"] if iface else "unknown",
                "rx_packets": iface["rx_packets"] if iface else 0,
                "tx_packets": iface["tx_packets"] if iface else 0,
                "rx_bytes": iface["rx_bytes"] if iface else 0,
                "tx_bytes": iface["tx_bytes"] if iface else 0,
                "errors": (iface["rx_errors"] + iface["tx_errors"]) if iface else 0,
                "dropped": (iface["rx_dropped"] + iface["tx_dropped"]) if iface else 0,
                "queue_length": queue.get("queue_length", 0),
                "backlog_packets": queue.get("backlog_packets", 0),
                "qdisc_drops": queue.get("dropped", 0),
            }
        )
    return rows


def compare_ospf_vs_ai(
    source: str,
    destination: str,
    convergence_link: dict[str, str] | None = None,
    method: str = "ospf",
    packet_count: int = 12,
) -> dict[str, Any]:
    """Compare ospf vs ai."""
    lab = discover_lab()
    if not lab["online"]:
        raise LabUnavailable(lab.get("error") or "Lab not running")

    source, destination = source.upper(), destination.upper()
    if source not in lab["ip_index"] or destination not in lab["ip_index"]:
        raise LabUnavailable(
            f"'{source}' or '{destination}' is not part of the running lab"
        )
    if source == destination:
        raise LabUnavailable(
            f"Source and destination are the same router ({source}). "
            "Pick two different routers to measure a path between them."
        )
    if method not in ROUTING_METHODS:
        raise LabUnavailable(
            f"Unknown routing method '{method}'. Use one of: {', '.join(ROUTING_METHODS)}"
        )

    G = lab_graph(lab)

    end_to_end = measure_path(source, destination, count=packet_count)
    end_to_end["loss_resolution_percent"] = round(100.0 / packet_count, 2)

    rib = ospf_rib_path(lab, source, destination, graph=G)
    live = real_ospf_path(
        lab,
        source,
        destination,
        target_ip=end_to_end.get("target_ip"),
        hops=end_to_end.get("hops"),
    )
    traced_ok = bool(live["path"]) and not live["truncated"] and live["path"][-1] == destination

    if rib and rib[-1] == destination:
        ospf = rib
        ospf_basis = "OSPF RIB on each router (show ip route ospf)"
    elif traced_ok:
        ospf = live["path"]
        ospf_basis = "Live forwarding path (traceroute)"
    else:
        observed = _diagnose(end_to_end) or (
            f"{source} and {destination} do answer each other "
            f"({end_to_end['packets_received']}/{end_to_end['packets_sent']} replies), "
            "but neither the OSPF RIB nor traceroute identifies the forwarding path"
        )
        raise LabUnavailable(
            f"No OSPF path between {source} and {destination}: {observed}"
        )

    ospf_measurements = _measure_path_hops(ospf, lab)

    signature = lab_signature(lab)
    ranked = rank_paths(G, source, destination, signature)
    if "error" in ranked:
        raise LabUnavailable(ranked["error"])
    ai = ranked["best"]["path"]
    ai_measurements = _measure_path_hops(ai, lab)

    from ai_route_service import rank_paths_dqn
    dqn_ranked = rank_paths_dqn(G, source, destination, signature)
    dqn = dqn_ranked["best"]["path"] if "error" not in dqn_ranked else []
    dqn_measurements = _measure_path_hops(dqn, lab) if dqn else {
        "segments": [], "total_latency_ms": None, "latency_margin_ms": None,
        "worst_segment_loss_percent": None, "measured_segments": 0, "reachable": False,
    }

    traced = resolve_traced_hops(end_to_end.get("hops", []), lab)
    walked_with_gaps = path_taken(traced, source)
    gaps = [part for part in walked_with_gaps if part.startswith("?hop")]
    traced_complete = not gaps
    walked = walked_with_gaps if traced_complete else []

    result: dict[str, Any] = {
        "available": True,
        "measured_at": time.time(),
        "source": source,
        "destination": destination,
        "methods": list(ROUTING_METHODS),
        "active_method": method,
        "ospf": _route_report(
            ospf, ospf_measurements, G, lab, ospf_basis, live["hops"]
        ),
        "ai": _route_report(
            ai,
            ai_measurements,
            G,
            lab,
            "Random Forest congestion-aware selection (modelled graph)",
            [],
        ),
        "dqn": _route_report(
            dqn,
            dqn_measurements,
            G,
            lab,
            "DQN Q-network selection (modelled graph)",
            [],
        ),
        "path_taken": walked,
        "path_taken_complete": traced_complete,
        "path_taken_gaps": gaps,
        "path_taken_matches": _matches_method(walked, ospf, ai, dqn),
        "forwarding_method": _forwarding_method(walked, ospf, ai, dqn),
        "end_to_end": {
            "latency_ms": end_to_end["latency_ms"],
            "rtt_min_ms": end_to_end["rtt_min_ms"],
            "rtt_max_ms": end_to_end["rtt_max_ms"],
            "jitter_ms": end_to_end["jitter_ms"],
            "packet_loss_percent": end_to_end["packet_loss_percent"],
            "hop_count": end_to_end["hop_count"],
            "reachable": end_to_end["reachable"],
            "target_ip": end_to_end["target_ip"],
            "packets_sent": end_to_end["packets_sent"],
            "packets_received": end_to_end["packets_received"],
            "loss_resolution_percent": end_to_end["loss_resolution_percent"],
            "addresses_tried": end_to_end["addresses_tried"],
            "hops": traced,
            "command": end_to_end["raw"]["ping"]["command"],
            "traceroute_command": end_to_end["raw"].get("traceroute", {}).get("command"),
            "traceroute_attempts": end_to_end["raw"].get("traceroute", {}).get("attempts"),
            "traceroute_complete": end_to_end["raw"].get("traceroute", {}).get("complete"),
            "diagnosis": _diagnose(end_to_end),
        },
        "ai_ranking_basis": (
            "Candidate paths are scored from live per-link ping RTT and loss, "
            "configured tc impairments, kernel-reported interface speed and OSPF "
            "costs. Only the selected path is measured end to end. A value shown "
            "as — was not observable for that candidate and was not invented."
        ),
        "ai_ranking": [
            {
                "path": s["path"],
                "quality": s["quality"],
                "estimated_latency_ms": s["estimated_latency_ms"],
                "estimated_bandwidth_mbps": s["estimated_bandwidth_mbps"],
                "estimated_packet_loss_percent": s["estimated_packet_loss_percent"],
                "total_cost": s["total_cost"],
                "hop_count": s["hop_count"],
                "measured": False,
            }
            for s in ranked["ranking"]
        ],
        "model": ranked["model"],
        "confidence": ranked["confidence"],
        "training_basis": ranked["training_basis"],
        "topology_signature": signature,
    }

    result["dqn_ranking"] = [
        {
            "path": s["path"],
            "quality": s["quality"],
            "q_value": s.get("q_value"),
            "estimated_latency_ms": s["estimated_latency_ms"],
            "estimated_bandwidth_mbps": s["estimated_bandwidth_mbps"],
            "estimated_packet_loss_percent": s["estimated_packet_loss_percent"],
            "total_cost": s["total_cost"],
            "hop_count": s["hop_count"],
            "measured": False,
        }
        for s in dqn_ranked.get("ranking", [])
    ]
    result["active"] = _active_method(
        method, ospf, ai, walked, lab, source, destination, dqn
    )
    result["comparison"] = _build_comparison(result)

    result["convergence_link"] = convergence_link or _convergence_link(
        ospf, lab, source, destination, graph=G
    )

    least = least_cost_path(G, source, destination)
    if least:
        modelled = result["ospf"]["computed"].get("total_cost", 0)
        result["ospf"]["computed"]["least_cost"] = least["cost"]
        result["ospf"]["computed"]["least_cost_path"] = least["path"]
        result["ospf"]["computed"]["cost_gap"] = round(modelled - least["cost"], 3)

    return result


def _method_paths(ospf: list[str], ai: list[str], dqn: list[str] | None = None) -> dict[str, list[str]]:
    paths = {"ospf": ospf, "ai": ai}
    if dqn is not None:
        paths["dqn"] = dqn
    return paths


_RIB_ENTRY = re.compile(
    r"^O[>*]*\s+(?P<prefix>\d+\.\d+\.\d+\.\d+/\d+)\s+\[(?P<dist>\d+)/(?P<metric>\d+)\]\s+"
    r"(?:is directly connected|(?:via|is directly connected,\s*)\s*(?P<nexthop>[\d.]+)?)"
)
_RIB_NEXTHOP = re.compile(r"(?:via\s+(?P<nexthop>[\d.]+))?")
_RIB_DIRECT = "is directly connected"


def _parse_ospf_rib(output: str) -> list[dict[str, Any]]:
    """Parse ospf rib."""
    entries: list[dict[str, Any]] = []
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped.startswith("O"):
            continue
        m = re.match(
            r"^O[>*]*\s+(?P<prefix>\d+\.\d+\.\d+\.\d+/\d+)\s+"
            r"\[(?P<distance>\d+)/(?P<metric>\d+)\]\s+(?P<rest>.*)$",
            stripped,
        )
        if not m:
            continue
        rest = m.group("rest")
        hop = re.search(r"via\s+(\d+\.\d+\.\d+\.\d+)", rest)
        entries.append(
            {
                "prefix": m.group("prefix"),
                "distance": int(m.group("distance")),
                "metric": int(m.group("metric")),
                "next_hop": hop.group(1) if hop else None,
                "connected": _RIB_DIRECT in rest,
            }
        )
    return entries


def _ospf_nexthop(entries: list[dict[str, Any]], dest_ip: str) -> dict[str, Any] | None:
    """Ospf nexthop."""
    try:
        target = ipaddress.ip_address(dest_ip)
    except ValueError:
        return None

    best: dict[str, Any] | None = None
    best_bits = -1
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry["prefix"], strict=False)
        except ValueError:
            continue
        if target not in network:
            continue
        if network.prefixlen > best_bits:
            best, best_bits = entry, network.prefixlen
    return best


def _directly_linked(lab: dict[str, Any], a: str, b: str) -> bool:
    """Directly linked."""
    conditions = _link_conditions(lab)
    for link in lab["links"]:
        if {link["source"], link["target"]} == {a, b} and _link_ends_up(
            lab, a, b, link.get("subnet"), conditions
        ):
            return True
    return False


def _device_for_address(lab: dict[str, Any], address: str) -> str | None:
    """Device for address."""
    exact = next(
        (
            d["id"]
            for d in lab["devices"]
            for addr in d["addresses"].values()
            if addr == address
        ),
        None,
    )
    if exact:
        return exact
    for link in lab["links"]:
        if address and link.get("subnet") and _in_subnet(address, link["subnet"]):
            for candidate in (link["source"], link["target"]):
                device = next(
                    (
                        d
                        for d in lab["devices"]
                        if d["id"] == candidate
                        and any(
                            _in_subnet(addr, link["subnet"])
                            for addr in d["addresses"].values()
                        )
                    ),
                    None,
                )
                if device:
                    return device["id"]
    return None


def ospf_rib_path(
    lab: dict[str, Any], source: str, destination: str, graph=None
) -> list[str]:
    """Ospf rib path."""
    dest_dev = next((d for d in lab["devices"] if d["id"] == destination), None)
    if not dest_dev or not any(d["id"] == source for d in lab["devices"]):
        return []
    if source == destination:
        return [source]

    candidates: list[list[str]] = []
    for address in dest_dev["addresses"].values():
        result = _rib_walk(lab, source, destination, address)
        if result is not None:
            candidates.append(result[1])

    if not candidates:
        return []
    if len(candidates) == 1:
        return candidates[0]

    graph = graph if graph is not None else lab_graph(lab)
    return min(candidates, key=lambda candidate: _path_cost(graph, candidate))


def _path_cost(G, path: list[str]) -> float:
    """Path cost."""
    total = 0.0
    for a, b in zip(path, path[1:]):
        if G.has_edge(a, b) and G[a][b].get("cost") is not None:
            total += float(G[a][b]["cost"])
    return total


def _rib_walk(
    lab: dict[str, Any], source: str, destination: str, target_ip: str
) -> tuple[float, list[str]] | None:
    """Rib walk."""
    path = [source]
    metric = 0.0
    current = source

    for _ in range(12):  # bounded so a routing loop cannot hang the request
        if current == destination:
            break

        if _directly_linked(lab, current, destination):
            path.append(destination)
            break

        dev = next((d for d in lab["devices"] if d["id"] == current), None)
        if not dev:
            break
        code, out = _exec(
            dev["container"], ["vtysh", "-c", "show ip route ospf"], timeout=20
        )
        if code != 0:
            break
        entry = _ospf_nexthop(_parse_ospf_rib(out), target_ip)
        if entry is None:
            break

        metric += float(entry["metric"])

        next_device = (
            _device_for_address(lab, entry["next_hop"]) if entry["next_hop"] else None
        )
        if not next_device:
            break
        if next_device in path:
            break
        path.append(next_device)
        current = next_device

    if path[0] != source or path[-1] != destination:
        return None
    return metric, path


def _forwarding_method(
    walked: list[str], ospf: list[str], ai: list[str], dqn: list[str] | None = None
) -> str | None:
    """Forwarding method."""
    if not walked:
        return None
    for name, path in _method_paths(ospf, ai, dqn).items():
        if path and walked == path:
            return name
    return None


def path_for_method(lab: dict[str, Any], method: str, source: str, destination: str) -> list[str]:
    """Path for method."""
    G = lab_graph(lab)
    signature = lab_signature(lab)
    if method == "ai":
        ranked = rank_paths(G, source, destination, signature)
        if "error" in ranked:
            raise LabUnavailable(ranked["error"])
        return ranked["best"]["path"]
    if method == "dqn":
        from ai_route_service import rank_paths_dqn
        ranked = rank_paths_dqn(G, source, destination, signature)
        if "error" in ranked:
            raise LabUnavailable(ranked["error"])
        return ranked["best"]["path"]
    if method == "ospf":
        rib = ospf_rib_path(lab, source, destination, graph=G)
        if rib and rib[-1] == destination:
            return rib
        target = reachable_target_address(lab, source, destination)
        live = real_ospf_path(lab, source, destination, target_ip=target)
        if live["path"] and not live["truncated"] and live["path"][-1] == destination:
            return live["path"]
        return []
    raise LabUnavailable(
        f"Unknown routing method '{method}'. Use one of: {', '.join(ROUTING_METHODS)}"
    )


def _matches_method(
    walked: list[str],
    ospf: list[str],
    ai: list[str],
    dqn: list[str] | None = None,
) -> dict[str, bool]:
    """Matches method."""
    return {
        name: bool(walked and path and walked == path)
        for name, path in _method_paths(ospf, ai, dqn).items()
    }


def _active_method(
    method: str,
    ospf: list[str],
    ai: list[str],
    walked: list[str],
    lab: dict[str, Any],
    source: str,
    destination: str,
    dqn: list[str] | None = None,
) -> dict[str, Any]:
    """Active method."""
    paths = _method_paths(ospf, ai, dqn)
    path = paths[method]
    labels = {
        "ospf": "OSPF (live forwarding)",
        "ai": "AI / Random Forest selection",
        "dqn": "AI / DQN selection",
    }
    in_effect = bool(walked and path and walked == path)
    steer = steer_plan(method, path, lab, source, destination)

    note = (
        "The routers are forwarding this path."
        if in_effect
        else "Selected, but the routers are still forwarding the OSPF path. "
        "Apply it to install a static route that overrides OSPF for this pair."
        if steer.get("applicable")
        else "Selected. It cannot be applied to the data plane because the next "
        "hop is not directly attached to the source router."
    )

    return {
        "method": method,
        "label": labels[method],
        "path": path,
        "in_effect": in_effect,
        "note": note,
        "steer": steer,
    }


def _diagnose(end_to_end: dict[str, Any]) -> str | None:
    """Diagnose."""
    if end_to_end["reachable"]:
        return None

    hops = end_to_end.get("hops") or []
    answered = [h for h in hops if h.get("rtt_ms") is not None]

    if not answered:
        return (
            f"{end_to_end['source']} cannot reach {end_to_end['target_ip']} at all. "
            "The source has no working route into that subnet."
        )
    if len(answered) == 1:
        return (
            f"{end_to_end['source']} reaches its first hop "
            f"({end_to_end['source_container']} -> gateway) but the path stops there. "
            "ICMP probes show no further answering hop; the cause was not measured "
            "and is not inferred here."
        )
    return (
        f"Path breaks after {len(answered)} hop(s); the remaining hops did not "
        "answer ICMP."
    )


def link_speed_mbps(client, lab: dict[str, Any], hop: dict[str, Any]) -> float | None:
    """Link speed mbps."""
    container = hop.get("container")
    interface = hop.get("interface")
    if not container or not interface:
        return None
    try:
        target = client.containers.get(container)
    except Exception:  # noqa: BLE001 - docker raises many shapes
        return None
    try:
        res = target.exec_run(["cat", f"/sys/class/net/{interface}/speed"])
        raw = getattr(res, "output", None)
        if isinstance(raw, (tuple, list)):
            raw = raw[0] if raw else None
        if isinstance(raw, bytes):
            raw = raw.decode()
        speed = int(str(raw).strip())
    except Exception:  # noqa: BLE001
        return None
    return None if speed <= 0 else round(float(speed), 2)


def _model_metrics(
    G: nx.Graph, path: list[str], measurements: dict[str, Any] | None = None,
    lab: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Model metrics."""
    measurements = measurements or {}
    known_costs: list[float] = []
    modelled = 0

    for a, b in zip(path, path[1:]):
        if not G.has_edge(a, b):
            continue
        edge_cost = G[a][b].get("cost")
        if edge_cost is not None:
            known_costs.append(float(edge_cost))
        modelled += 1

    hops = _path_ifaces(path, lab) if lab else []
    bottleneck: float | None = None
    if hops and lab:
        client = _client()
        for hop in hops:
            if hop.get("kind") != "transit":
                continue
            speed = link_speed_mbps(client, lab, hop)
            if speed is None:
                continue
            bottleneck = speed if bottleneck is None else min(bottleneck, speed)

    return {
        "bandwidth": bottleneck,
        "bandwidth_basis": (
            "speed reported by the kernel for the bottleneck transit interface"
            if bottleneck is not None
            else "not measurable on this link (the kernel reports no speed)"
        ),
        "latency": measurements.get("total_latency_ms"),
        "packet_loss": measurements.get("worst_segment_loss_percent"),
        "latency_basis": "sum of the hop-to-hop ping RTTs actually measured",
        "total_cost": round(sum(known_costs), 3) if known_costs else None,
        "modelled_hops": modelled,
        "path_hops": len(path) - 1,
    }


def _route_report(
    path: list[str],
    measurements: dict[str, Any],
    G: nx.Graph,
    lab: dict[str, Any],
    basis: str,
    hops: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "path": path,
        "hop_count": len(path) - 1,
        "basis": basis,
        "latency_ms": measurements["total_latency_ms"],
        "latency_margin_ms": measurements.get("latency_margin_ms"),
        "reachable": measurements["reachable"],
        "measured_segments": measurements["measured_segments"],
        "segments": measurements["segments"],
        "hops": hops or [],
        "links": _link_metrics(path, lab),
        "computed": _model_metrics(G, path, measurements, lab),
    }


def _first_transit_link(path: list[str], lab: dict) -> dict[str, str] | None:
    """First transit link."""
    for hop in _path_ifaces(path, lab):
        if hop.get("kind") == "transit":
            return {"container": hop["container"], "interface": hop["interface"]}
    return None


def _convergence_link(
    path: list[str],
    lab: dict[str, Any],
    source: str | None = None,
    destination: str | None = None,
    graph: nx.Graph | None = None,
) -> dict[str, str] | None:
    """Convergence link."""
    transit = [h for h in _path_ifaces(path, lab) if h.get("kind") == "transit"]
    if not transit:
        return None

    G = graph if graph is not None else lab_graph(lab)
    src = source or transit[0].get("from")
    dst = destination or transit[0].get("to")

    for hop in transit:
        a, b = hop.get("from"), hop.get("to")
        if not (a and b) or not G.has_edge(a, b):
            continue
        trimmed = G.copy()
        trimmed.remove_edge(a, b)
        try:
            survives = bool(
                src
                and dst
                and trimmed.has_node(src)
                and trimmed.has_node(dst)
                and nx.has_path(trimmed, src, dst)
            )
        except nx.NetworkXError:  # noqa: PERF203 - has_path is the check
            survives = False
        if survives:
            return {"container": hop["container"], "interface": hop["interface"]}

    first = transit[0]
    return {"container": first["container"], "interface": first["interface"]}


def least_cost_path(
    G: nx.Graph, source: str, destination: str
) -> dict[str, Any] | None:
    """Least cost path."""
    if source not in G or destination not in G:
        return None
    # A missing cost is not a measured cost. It is given a neutral traversal
    # weight here only so graph search can proceed; it is never reported as cost.
    def weight(_u, _v, attrs):
        value = attrs.get("cost")
        return float(value) if value is not None else 1.0

    try:
        path = nx.dijkstra_path(G, source, destination, weight=weight)
    except (nx.NetworkXNoPath, nx.NodeNotFound):
        return None
    known = [
        float(G[a][b]["cost"])
        for a, b in zip(path, path[1:])
        if G[a][b].get("cost") is not None
    ]
    return {"path": path, "cost": round(sum(known), 3) if known else None}



ROUTING_METHODS = ("ospf", "ai", "dqn")


def resolve_traced_hops(
    hops: list[dict[str, Any]], lab: dict[str, Any]
) -> list[dict[str, Any]]:
    """Resolve traced hops."""
    owners = _ip_owner_index(lab)
    resolved: list[dict[str, Any]] = []
    for hop in hops:
        address = hop.get("address")
        resolved.append(
            {
                "hop": hop.get("hop"),
                "address": address,
                "device": owners.get(address) if address else None,
                "rtt_ms": hop.get("rtt_ms"),
            }
        )
    return resolved


def path_taken(traced: list[dict[str, Any]], source: str) -> list[str]:
    """Path taken."""
    chain = [source]
    for hop in traced:
        device = hop.get("device")
        if not device:
            chain.append(f"?hop{hop.get('hop')}")
            continue
        if device != chain[-1]:
            chain.append(device)
    return chain


def _build_comparison(result: dict[str, Any]) -> dict[str, Any]:
    """Build comparison."""
    ospf, ai, dqn = result["ospf"], result["ai"], result.get("dqn", {})

    def fmt(value, unit="ms", digits=3):
        return "n/a" if value is None else f"{value:.{digits}f} {unit}"

    def margin(report):
        value = report.get("latency_margin_ms")
        return float(value) if value is not None else None

    def with_margin(report):
        value = margin(report)
        return fmt(report.get("latency_ms")) + (f" ±{value:.3f}" if value is not None else "")

    def winner(ospf_value, ai_value, dqn_value, lower_is_better: bool):
        vals = [("ospf", ospf_value), ("ai", ai_value), ("dqn", dqn_value)]
        vals = [(n, v) for n, v in vals if v is not None]
        if not vals:
            return "n/a"
        best = min(vals, key=lambda x: x[1])[0] if lower_is_better else max(vals, key=lambda x: x[1])[0]
        if all(v == vals[0][1] for _, v in vals):
            return "tie"
        return best

    rows = []

    ospf_lat, ai_lat, dqn_lat = ospf["latency_ms"], ai["latency_ms"], dqn.get("latency_ms")
    rows.append({
        "parameter": "Latency (RTT)",
        "ospf": with_margin(ospf),
        "ai": with_margin(ai),
        "dqn": with_margin(dqn) if dqn else "n/a",
        "winner": winner(ospf_lat, ai_lat, dqn_lat, True),
        "detail": "measured hop-to-hop ping RTTs; margins are measured spread",
    })

    dqn_hops = dqn.get("hop_count") if dqn else None
    rows.append({
        "parameter": "Hop Count",
        "ospf": f"{ospf['hop_count']} hops",
        "ai": f"{ai['hop_count']} hops",
        "dqn": "n/a" if dqn_hops is None else f"{dqn_hops} hops",
        "winner": winner(ospf["hop_count"], ai["hop_count"], dqn_hops, True),
        "detail": "fewer hops wins; equal paths are a tie",
    })

    ospf_cost = ospf["computed"].get("total_cost")
    ai_cost = ai["computed"].get("total_cost")
    dqn_cost = (dqn.get("computed") or {}).get("total_cost") if dqn else None
    rows.append({
        "parameter": "Path Cost",
        "ospf": "n/a" if ospf_cost is None else f"{ospf_cost:g}",
        "ai": "n/a" if ai_cost is None else f"{ai_cost:g}",
        "dqn": "n/a" if dqn_cost is None else f"{dqn_cost:g}",
        "winner": winner(ospf_cost, ai_cost, dqn_cost, True),
        "detail": "sum of OSPF interface costs on each path",
    })

    ospf_bw, ai_bw, dqn_bw = (
        ospf["computed"]["bandwidth"], ai["computed"]["bandwidth"],
        dqn.get("computed", {}).get("bandwidth"),
    )
    rows.append({
        "parameter": "Min Link Speed",
        "ospf": fmt(ospf_bw, "Mbps", 0),
        "ai": fmt(ai_bw, "Mbps", 0),
        "dqn": fmt(dqn_bw, "Mbps", 0) if dqn else "n/a",
        "winner": winner(ospf_bw, ai_bw, dqn_bw, False),
        "detail": "bottleneck interface speed read from /sys/class/net",
    })

    ospf_loss, ai_loss, dqn_loss = (
        ospf["computed"]["packet_loss"], ai["computed"]["packet_loss"],
        dqn.get("computed", {}).get("packet_loss"),
    )
    rows.append({
        "parameter": "Worst Packet Loss",
        "ospf": fmt(ospf_loss, "%", 2),
        "ai": fmt(ai_loss, "%", 2),
        "dqn": fmt(dqn_loss, "%", 2) if dqn else "n/a",
        "winner": winner(ospf_loss, ai_loss, dqn_loss, True),
        "detail": "worst hop-to-hop ping on the path",
    })

    rows.append({
        "parameter": "Reachable",
        "ospf": "yes" if ospf["reachable"] else "no",
        "ai": "yes" if ai["reachable"] else "no",
        "dqn": ("yes" if dqn.get("reachable") else "no") if dqn else "n/a",
        "winner": "tie",
        "detail": "all hops answered ping",
    })

    return {"rows": rows, "end_to_end": result["end_to_end"]}


def _winner(ospf_value, ai_value, lower_is_better: bool) -> str:
    """Winner."""
    if ospf_value is None or ai_value is None:
        return "n/a"
    if ospf_value == ai_value:
        return "tie"
    ai_better = ai_value < ospf_value if lower_is_better else ai_value > ospf_value
    return "ai" if ai_better else "ospf"
