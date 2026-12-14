"""Convergence-time measurement."""

from __future__ import annotations

import time
from typing import Any

from metrics_collector import (
    LabUnavailable,
    _client,
    _container,
    probe_ping,
    set_link_state,
)


def measure_convergence(
    source: str,
    destination: str,
    link: dict[str, str],
    timeout: float = 60.0,
    poll_interval: float = 0.25,
) -> dict[str, Any]:
    """Measure convergence."""
    client = _client()

    from lab_topology import discover_lab

    lab = discover_lab()
    if not lab["online"]:
        raise LabUnavailable(lab.get("error") or "Lab not running")

    container_map = lab["container_map"]
    ip_index = lab["ip_index"]

    src, dst = source.upper(), destination.upper()
    if src not in container_map or dst not in ip_index:
        raise LabUnavailable(f"'{source}'/'{destination}' not part of the running lab")

    source_container = container_map[src]
    target_ip = ip_index[dst]

    def ping_source(count: int, interval: float, wait: float = 1):
        return probe_ping(
            client,
            source_container,
            target_ip,
            count=count,
            interval=interval,
            wait_seconds=wait,
        )

    container_name = link["container"]
    interface = link["interface"]

    container = _container(client, container_name)
    _, before_out = container.exec_run(["ip", "-s", "link", "show", interface], demux=True)
    from metrics_collector import _demux, parse_link_stats

    before = parse_link_stats(_demux(before_out))
    was_up = bool(before) and before[0]["state"] == "up"

    no_alternate = not _has_alternate_path(lab, container_name, interface)

    baseline = ping_source(2, 0.1)
    if not baseline["reachable"]:
        return {
            "source": source,
            "destination": destination,
            "link": link,
            "convergence_ms": None,
            "detected": False,
            "baseline_reachable": False,
            "recovered_reachable": False,
            "post_recovery_latency_ms": None,
            "post_recovery_loss_percent": None,
            "poll_attempts": 0,
            "timeout_seconds": timeout,
            "link_restored": bool(was_up),
            "link_was_down_before": not was_up,
            "alternate_path_exists": not no_alternate,
            "failure_detected_ms": None,
            "recovery_from_failure_ms": None,
            "note": (
                f"{source} could not reach {destination} before the link was "
                "touched, so there is no working path to recover. The link was "
                "not broken."
            ),
            "destination_avoided_failed_link": False,
        }

    link_state = set_link_state(client, container_name, interface, up=False)
    started = time.perf_counter()

    failure_after: float | None = None
    recovered_after: float | None = None
    attempts = 0
    try:
        while time.perf_counter() - started < timeout:
            attempts += 1
            probe = ping_source(1, 0.05, wait=1)
            elapsed = time.perf_counter() - started
            if probe["reachable"]:
                if failure_after is not None:
                    recovered_after = elapsed
                    break
            elif failure_after is None:
                failure_after = elapsed
            time.sleep(poll_interval)
    finally:
        restored = set_link_state(client, container_name, interface, up=True) if was_up else None

    after = ping_source(3, 0.1)

    avoided = failure_after is None and after["reachable"]

    if avoided:
        note = (
            f"{source} -> {destination} kept answering after {container_name}/"
            f"{interface} was taken down, so this pair never crossed that link "
            "and there is no failure-over time to measure."
        )
    elif failure_after is not None and recovered_after is None:
        note = (
            "This link is the only route between its two ends, so there was "
            "nothing to fail over to. Convergence is undefined for it, not "
            "unmeasured."
            if no_alternate
            else "The pair did not recover within the timeout."
        )
    else:
        note = None

    return {
        "source": source,
        "destination": destination,
        "link": link,
        "convergence_ms": round(recovered_after * 1000, 1) if recovered_after is not None else None,
        "detected": recovered_after is not None,
        "baseline_reachable": baseline["reachable"],
        "recovered_reachable": after["reachable"],
        "post_recovery_latency_ms": after["rtt_avg_ms"],
        "post_recovery_loss_percent": after["loss_percent"],
        "failure_detected_ms": (
            round(failure_after * 1000, 1) if failure_after is not None else None
        ),
        "recovery_from_failure_ms": (
            round((recovered_after - failure_after) * 1000, 1)
            if recovered_after is not None and failure_after is not None
            else None
        ),
        "poll_attempts": attempts,
        "timeout_seconds": timeout,
        "link_down_confirmed": bool(link_state.get("ok")),
        "link_restored": bool(was_up),
        "link_was_down_before": not was_up,
        "alternate_path_exists": not no_alternate,
        "note": note,
        "destination_avoided_failed_link": avoided,
    }


def _has_alternate_path(
    lab: dict[str, Any], container: str, interface: str
) -> bool:
    """Has alternate path."""
    import ipaddress

    import networkx as nx

    from ospf_ai_service import lab_graph

    device = next(
        (d for d in lab.get("devices", []) if d.get("container") == container), None
    )
    if not device:
        return True
    address = (device.get("addresses") or {}).get(interface)
    if not address:
        return True

    ends: list[str] | None = None
    for link in lab.get("links", []):
        try:
            network = ipaddress.ip_network(link.get("subnet") or "", strict=False)
        except ValueError:
            continue
        if ipaddress.ip_address(address) in network:
            ends = sorted([link.get("source"), link.get("target")])
            break
    if not ends or len(ends) != 2 or not all(ends):
        return True

    graph = lab_graph(lab)
    if not graph.has_edge(*ends):
        return True
    trimmed = graph.copy()
    trimmed.remove_edge(*ends)
    if not trimmed.has_node(ends[0]) or not trimmed.has_node(ends[1]):
        return True
    return nx.has_path(trimmed, ends[0], ends[1])
