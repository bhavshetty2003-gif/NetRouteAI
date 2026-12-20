"""Real network metrics measured from the running Docker/FRR OSPF lab."""

from __future__ import annotations

import re
import shlex
import statistics
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

import docker
from docker.errors import DockerException, NotFound

from lab_topology import discover_lab

_POOL = ThreadPoolExecutor(max_workers=16, thread_name_prefix="metric")

_PING_STATS = re.compile(
    r"(?P<sent>\d+) packets transmitted, (?P<received>\d+) packets received"
    r"(?:, (?P<loss>[\d.]+)% packet loss)?"
)
_PING_RTT = re.compile(
    r"(?:round-trip|rtt)\s+min/avg/max(?:/mdev)?\s*=\s*"
    r"([\d.]+)/([\d.]+)/([\d.]+)(?:/([\d.]+))?"
)


class LabUnavailable(RuntimeError):
    """Lab unavailable."""


def _client() -> docker.DockerClient:
    try:
        return docker.from_env()
    except DockerException as exc:  # pragma: no cover - environment dependent
        raise LabUnavailable(f"Docker daemon unreachable: {exc}") from exc


def _container(client: docker.DockerClient, name: str):
    try:
        return client.containers.get(name)
    except (NotFound, DockerException) as exc:
        raise LabUnavailable(f"Container '{name}' not available: {exc}") from exc


def _exec(
    container, cmd: list[str], timeout: int = 15, stdin: str | None = None
) -> tuple[int, str]:
    """Exec."""
    try:
        if isinstance(container, str):
            container = _client().containers.get(container)
        if stdin is not None:
            script = "printf %s " + shlex.quote(stdin)
            cmd = ["sh", "-c", f"{script}| {shlex.join(cmd)}"]
        plain = cmd
        if timeout is not None and timeout > 0:
            cmd = ["timeout", "-k", "2", str(int(timeout))] + cmd
        res = container.exec_run(cmd, demux=True)
    except (DockerException, NotFound) as exc:
        return 1, str(exc)
    except Exception as exc:  # noqa: BLE001 - docker raises many shapes
        return 1, str(exc)

    code, out = res.exit_code, _demux(res.output)

    if code == 127 and "not found" in out.lower() and "timeout" in out.lower():
        try:
            res = container.exec_run(plain, demux=True)
        except Exception as exc:  # noqa: BLE001
            return 1, str(exc)
        return res.exit_code, _demux(res.output)

    return code, out


def _demux(raw: Any) -> str:
    """Demux."""
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode(errors="replace")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, tuple):
        parts = [_demux(chunk) for chunk in raw]
        return "".join(p for p in parts if p)
    return str(raw)


def parse_ping(output: str) -> dict[str, Any]:
    """Parse ping."""
    result: dict[str, Any] = {
        "reachable": False,
        "sent": 0,
        "received": 0,
        "loss_percent": 100.0,
        "rtt_min_ms": None,
        "rtt_avg_ms": None,
        "rtt_max_ms": None,
        "rtt_mdev_ms": None,
        "jitter_ms": None,
    }

    samples = [float(x) for x in re.findall(r"time[=<]\s*([\d.]+)\s*ms", output)]
    result["samples"] = samples
    if len(samples) > 1:
        result["jitter_ms"] = round(statistics.stdev(samples), 4)
        result["rtt_min_ms"] = result["rtt_min_ms"] or min(samples)
        result["rtt_avg_ms"] = result["rtt_avg_ms"] or round(statistics.mean(samples), 4)
        result["rtt_max_ms"] = result["rtt_max_ms"] or max(samples)

    m = _PING_STATS.search(output)
    if m:
        result["sent"] = int(m.group("sent"))
        result["received"] = int(m.group("received"))
        if m.group("loss") is not None:
            result["loss_percent"] = float(m.group("loss"))
        elif result["sent"]:
            result["loss_percent"] = round(
                (result["sent"] - result["received"]) / result["sent"] * 100, 2
            )

    r = _PING_RTT.search(output)
    if r:
        result["rtt_min_ms"] = float(r.group(1))
        result["rtt_avg_ms"] = float(r.group(2))
        result["rtt_max_ms"] = float(r.group(3))
        result["rtt_mdev_ms"] = float(r.group(4)) if r.group(4) else None
        if result["jitter_ms"] is None and result["rtt_mdev_ms"] is not None:
            result["jitter_ms"] = result["rtt_mdev_ms"]
        result["reachable"] = result["received"] > 0
    return result


def _parse_per_hop_rtts(output: str) -> list[float]:
    rtts: list[float] = []
    for line in output.splitlines():
        m = re.search(r"([\d.]+)\s*ms", line)
        if m:
            rtts.append(float(m.group(1)))
    return rtts


def parse_traceroute(output: str) -> dict[str, Any]:
    """Parse traceroute."""
    hops: list[dict[str, Any]] = []
    raw_lines: list[str] = []
    for line in output.splitlines():
        m = re.match(r"\s*(\d+)\s+(.*)$", line)
        if not m:
            continue
        raw_lines.append(line)
        idx = int(m.group(1))
        rest = m.group(2)
        if rest.strip().startswith("*"):
            hops.append({"hop": idx, "address": None, "rtt_ms": None})
            continue
        addr = re.match(r"([0-9a-fA-F:.]+)", rest.strip())
        rtts = _parse_per_hop_rtts(rest)
        hops.append(
            {
                "hop": idx,
                "address": addr.group(1) if addr else None,
                "rtt_ms": statistics.mean(rtts) if rtts else None,
            }
        )

    answered = [h for h in hops if h["rtt_ms"] is not None]
    return {
        "hop_count": len(answered),
        "max_hops": len(hops),
        "hops": hops,
        "raw_lines": raw_lines,
        "reached": bool(answered),
    }


def parse_qdisc(output: str) -> dict[str, Any]:
    """Parse qdisc."""
    result: dict[str, dict[str, Any]] = {}
    current: str | None = None

    for raw in output.splitlines():
        line = raw.strip()
        if not line:
            continue

        head = re.match(r"qdisc\s+(\S+)\s+\S+:\s+dev\s+(\S+)", line)
        if head:
            current = head.group(2)
            result[current] = {
                "kind": head.group(1),
                "queue_length": 0,
                "sent_bytes": 0,
                "sent_packets": 0,
                "dropped": 0,
                "overlimits": 0,
                "requeues": 0,
                "backlog_bytes": 0,
                "backlog_packets": 0,
            }
            continue

        if current is None:
            continue

        m = re.search(
            r"Sent\s+(\d+)\s+bytes\s+(\d+)\s+pkt.*?dropped\s+(\d+),\s*"
            r"overlimits\s+(\d+)\s+requeues\s+(\d+)",
            line,
        )
        if m:
            entry = result[current]
            entry["sent_bytes"] = int(m.group(1))
            entry["sent_packets"] = int(m.group(2))
            entry["dropped"] = int(m.group(3))
            entry["overlimits"] = int(m.group(4))
            entry["requeues"] = int(m.group(5))
            continue

        b = re.search(r"backlog\s+(\d+)b\s+(\d+)p", line)
        if b:
            result[current]["backlog_bytes"] = int(b.group(1))
            result[current]["backlog_packets"] = int(b.group(2))
            continue

        n = re.search(r"delay\s+([\d.]+ms]+)", line)
        if n:
            result[current]["netem_delay"] = n.group(1)
    return result


def _counter_row(block: str, prefix: str) -> tuple[int, int, int, int, int, int]:
    """Counter row."""
    lines = block.splitlines()
    for i, line in enumerate(lines):
        if not line.strip().startswith(f"{prefix}:"):
            continue
        values: list[int] = []
        for nxt in lines[i + 1:]:
            toks = nxt.split()
            if not toks:
                continue
            if all(t.isdigit() for t in toks):
                values = [int(t) for t in toks]
            break
        if len(values) >= 4:
            return (values[0], values[1], values[2], values[3], *values[4:6])
        return (0, 0, 0, 0, 0, 0)
    return (0, 0, 0, 0, 0, 0)


def parse_link_stats(output: str) -> list[dict[str, Any]]:
    """Parse link stats."""
    interfaces: list[dict[str, Any]] = []
    blocks = re.split(r"(?m)^\d+:\s", output)
    for block in blocks:
        block = block.strip()
        if not block or ":" not in block:
            continue
        name = block.split(":", 1)[0].split("@")[0].strip()
        if not name or name == "lo":
            continue
        entry: dict[str, Any] = {
            "name": name,
            "state": "down",
            "rx_bytes": 0,
            "rx_packets": 0,
            "rx_errors": 0,
            "rx_dropped": 0,
            "tx_bytes": 0,
            "tx_packets": 0,
            "tx_errors": 0,
            "tx_dropped": 0,
        }
        if re.search(r"state\s+(UP|UNKNOWN)", block):
            entry["state"] = "up"

        rx = _counter_row(block, "RX")
        tx = _counter_row(block, "TX")
        entry.update(
            {
                "rx_bytes": rx[0],
                "rx_packets": rx[1],
                "rx_errors": rx[2],
                "rx_dropped": rx[3],
                "tx_bytes": tx[0],
                "tx_packets": tx[1],
                "tx_errors": tx[2],
                "tx_dropped": tx[3],
            }
        )
        interfaces.append(entry)
    return interfaces


def probe_ping(
    client,
    container_name: str,
    target_ip: str,
    count: int = 5,
    interval: float = 0.2,
    wait_seconds: float = 2,
) -> dict[str, Any]:
    """Probe ping."""
    container = _container(client, container_name)
    cmd = ["ping", "-c", str(count), "-i", str(interval), "-W", str(wait_seconds), target_ip]
    code, out = _exec(container, cmd, timeout=count * interval + 10)
    parsed = parse_ping(out)
    parsed["command"] = " ".join(cmd)
    parsed["source"] = container_name
    parsed["target"] = target_ip
    parsed["exit_code"] = code
    parsed["raw_output"] = out
    return parsed


def probe_traceroute(
    client, container_name: str, target_ip: str, max_hops: int = 12, attempts: int = 3
) -> dict[str, Any]:
    """Probe traceroute."""
    container = _container(client, container_name)
    best: dict[str, Any] | None = None
    commands: list[str] = []

    for attempt in range(max(1, attempts)):
        if attempt:
            time.sleep(1.0)
        probes = 3 if attempt == 0 else 1
        cmd = ["traceroute", "-n", "-m", str(max_hops), "-w", "1", "-q", str(probes)]
        cmd += [target_ip]
        commands.append(" ".join(cmd))
        code, out = _exec(container, cmd, timeout=max_hops * probes + 10)
        parsed = parse_traceroute(out)
        parsed["exit_code"] = code
        best = _merge_traceroute(best, parsed)
        if best.get("complete"):
            break

    assert best is not None
    best["command"] = commands[0]
    best["commands"] = commands
    best["attempts"] = len(commands)
    best["source"] = container_name
    best["target"] = target_ip
    return best


def _merge_traceroute(
    previous: dict[str, Any] | None, current: dict[str, Any]
) -> dict[str, Any]:
    """Merge traceroute."""
    if previous is None:
        merged = dict(current)
    else:
        earlier = {h["hop"]: h for h in previous.get("hops", [])}
        hops = []
        for hop in current.get("hops", []):
            if hop.get("address") is None and hop["hop"] in earlier:
                recovered = earlier[hop["hop"]]
                if recovered.get("address") is not None:
                    hop = dict(hop)
                    hop["address"] = recovered["address"]
                    hop["rtt_ms"] = hop.get("rtt_ms") or recovered.get("rtt_ms")
                    hop["recovered_from_earlier_run"] = True
            hops.append(hop)
        merged = dict(current)
        merged["hops"] = hops

    hops = merged.get("hops", [])
    answered = [h for h in hops if h.get("address")]
    merged["answered_hops"] = len(answered)
    merged["complete"] = bool(answered) and len(answered) == len(hops)
    merged["hop_count"] = len(answered)
    return merged


def probe_interfaces(client, container_name: str) -> dict[str, Any]:
    """Probe interfaces."""
    container = _container(client, container_name)
    _, links_out = _exec(container, ["ip", "-s", "link"])
    _, qdisc_out = _exec(container, ["tc", "-s", "qdisc", "show"])
    return {
        "container": container_name,
        "interfaces": parse_link_stats(links_out),
        "queues": parse_qdisc(qdisc_out),
    }


def probe_resources(client, container_name: str) -> dict[str, Any]:
    """Probe resources."""
    container = _container(client, container_name)

    stats = None
    try:
        stats = container.stats(stream=False)
    except Exception:  # noqa: BLE001 - the daemon may refuse a sample
        stats = None
    if isinstance(stats, dict) and stats.get("cpu_stats"):
        return _parse_docker_stats(stats, container_name)

    cpu = _cgroup_cpu(container)
    memory = _cgroup_memory(container)
    return {
        "container": container_name,
        "cpu": cpu,
        "memory": memory,
        "source": "cgroup",
    }


def _parse_docker_stats(stats: dict[str, Any], container_name: str) -> dict[str, Any]:
    """Parse docker stats."""
    cpu_stats = stats.get("cpu_stats") or {}
    precpu_stats = stats.get("precpu_stats") or {}

    def _total(entry: dict[str, Any]) -> int:
        usage = (entry.get("cpu_usage") or {}).get("total_usage")
        return int(usage) if isinstance(usage, (int, float)) else 0

    cpu_delta = _total(cpu_stats) - _total(precpu_stats)
    system_delta = int(cpu_stats.get("system_cpu_usage") or 0) - int(
        precpu_stats.get("system_cpu_usage") or 0
    )
    online_cpus = int(cpu_stats.get("online_cpus") or 0) or 1
    usage_percent = 0.0
    if cpu_delta > 0 and system_delta > 0:
        usage_percent = round((cpu_delta / system_delta) * online_cpus * 100.0, 2)

    memory_stats = stats.get("memory_stats") or {}
    usage = int(memory_stats.get("usage") or 0)
    limit = int(memory_stats.get("limit") or 0)
    cache = int(memory_stats.get("stats", {}).get("inactive_file") or 0) if isinstance(
        memory_stats.get("stats"), dict
    ) else 0
    own = max(0, usage - cache)

    memory: dict[str, Any] = {
        "total_kb": limit // 1024 if limit else 0,
        "used_kb": usage // 1024,
        "available_kb": max(0, limit - usage) // 1024 if limit else 0,
        "usage_percent": round((usage / limit) * 100.0, 2) if limit else 0.0,
        "cache_kb": cache // 1024,
        "own_kb": own // 1024,
    }

    return {
        "container": container_name,
        "cpu": {"usage_percent": usage_percent},
        "memory": memory,
        "source": "docker stats",
    }


def _cgroup_cpu(container) -> dict[str, Any]:
    """Cgroup cpu."""
    for path, scale, keys in (
        ("/sys/fs/cgroup/cpu.stat", 1000.0, ("usage_usec",)),
        ("/sys/fs/cgroup/cpu/cpuacct.usage", 1e-6, ()),
    ):
        try:
            _, out = _exec(container, ["cat", path])
        except Exception:  # noqa: BLE001
            continue
        if not out.strip():
            continue
        if keys:
            for line in out.splitlines():
                key, _, value = line.partition(" ")
                if key.strip() in keys and value.strip().isdigit():
                    return {"usage_ms": int(int(value.strip()) * scale)}
        elif out.strip().isdigit():
            return {"usage_ms": int(int(out.strip()) / 1e6)}
    return {"usage_ms": 0}


def _cgroup_memory(container) -> dict[str, Any]:
    """Cgroup memory."""
    usage = 0
    limit = 0
    for current_path, max_path in (
        ("/sys/fs/cgroup/memory.current", "/sys/fs/cgroup/memory.max"),
        (
            "/sys/fs/cgroup/memory/memory.usage_in_bytes",
            "/sys/fs/cgroup/memory/memory.limit_in_bytes",
        ),
    ):
        try:
            _, cur = _exec(container, ["cat", current_path])
            _, mx = _exec(container, ["cat", max_path])
        except Exception:  # noqa: BLE001
            continue
        cur = cur.strip()
        if not cur.isdigit():
            continue
        usage = int(cur)
        mx = mx.strip()
        limit = 0 if not mx.isdigit() else int(mx)
        break
    if not usage:
        return {"total_kb": 0, "used_kb": 0, "available_kb": 0, "usage_percent": 0.0}
    return {
        "total_kb": limit // 1024 if limit else 0,
        "used_kb": usage // 1024,
        "available_kb": max(0, limit - usage) // 1024 if limit else 0,
        "usage_percent": round((usage / limit) * 100.0, 2) if limit else 0.0,
    }


def probe_ospf(client, container_name: str) -> dict[str, Any]:
    """Probe ospf."""
    container = _container(client, container_name)
    _, neigh = _exec(container, ["vtysh", "-c", "show ip ospf neighbor"])
    _, route = _exec(container, ["vtysh", "-c", "show ip route"])
    _, proc = _exec(container, ["vtysh", "-c", "show ip ospf"])
    return {
        "container": container_name,
        "neighbors": parse_ospf_neighbors(neigh),
        "routes": parse_ospf_routes(route),
        "spf": parse_ospf_process(proc),
    }


def parse_ospf_neighbors(output: str) -> list[dict[str, Any]]:
    neighbors: list[dict[str, Any]] = []
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 7 or not re.match(r"^\d+\.\d+\.\d+\.\d+$", parts[0]):
            continue
        state = parts[2]
        neighbors.append(
            {
                "neighbor_id": parts[0],
                "priority": parts[1],
                "state": state,
                "up_time": parts[3],
                "dead_time": parts[4],
                "address": parts[5],
                "interface": parts[6],
                "full": state.startswith("Full"),
            }
        )
    return neighbors


def parse_ospf_routes(output: str) -> list[dict[str, Any]]:
    routes: list[dict[str, Any]] = []
    for line in output.splitlines():
        m = re.match(
            r"^(?P<code>[OCSKT*>]+)\s+(?P<prefix>\S+)\s+\[(?P<dist>\d+)/(?P<cost>\d+)\]"
            r"(?:\s+is directly connected)?(?:\s+via\s+(?P<via>\S+))?",
            line.strip(),
        )
        if not m:
            continue
        routes.append(
            {
                "code": m.group("code"),
                "prefix": m.group("prefix"),
                "distance": int(m.group("dist")),
                "cost": int(m.group("cost")),
                "via": m.group("via"),
                "ospf": m.group("code").find("O") >= 0,
                "connected": "directly connected" in line,
            }
        )
    return routes


def parse_ospf_process(output: str) -> dict[str, Any]:
    info: dict[str, Any] = {}
    m = re.search(r"SPF algorithm last executed ([\dhm ]+)ago", output)
    if m:
        info["spf_last_executed"] = m.group(1).strip()
    m = re.search(r"Last SPF duration (\d+) usecs", output)
    if m:
        info["spf_duration_us"] = int(m.group(1))
    m = re.search(r"Number of external LSA (\d+)", output)
    if m:
        info["external_lsa"] = int(m.group(1))
    m = re.search(r"This router is an (\w+), ABR type is: (\w+)", output)
    if m:
        info["role"] = f"{m.group(1)} ({m.group(2)} ABR)"
    return info


def interface_speed_mbps(
    client, container_name: str, interface: str | None
) -> float | None:
    """Kernel-reported interface speed, or None when the kernel reports none.

    Utilization must never be computed from an assumed link speed.
    """
    if not interface:
        return None
    try:
        container = _container(client, container_name)
        _, out = _exec(
            container, ["cat", f"/sys/class/net/{interface}/speed"], timeout=5
        )
        speed = int(str(out).strip())
    except Exception:  # noqa: BLE001 - docker and virtual interfaces vary
        return None
    return None if speed <= 0 else float(speed)


def measure_bandwidth(
    client,
    container_name: str,
    peer_ips: list[str],
    duration: float = 2.0,
    samples: int | None = None,
) -> dict[str, Any]:
    """Measure bandwidth."""
    container = _container(client, container_name)

    total_seconds = max(0.5, float(duration))
    rounds = samples if samples is not None else max(1, min(3, int(total_seconds / 0.6)))
    round_seconds = total_seconds / rounds

    def counters() -> dict[str, tuple[int, int]]:
        _, out = _exec(container, ["cat", "/proc/net/dev"])
        parsed: dict[str, tuple[int, int]] = {}
        for line in out.splitlines()[2:]:
            parts = line.replace(":", "").split()
            if len(parts) < 10:
                continue
            parsed[parts[0]] = (int(parts[1]), int(parts[9]))
        return parsed

    def stimulus(ips: list[str], interval: str, size: str) -> list[Any]:
        procs: list[Any] = []
        count = max(1, int(round_seconds / float(interval)))
        for ip in ips:
            try:
                procs.append(
                    container.exec_run(
                        ["ping", "-i", interval, "-s", size, "-c", str(count), "-W", "1", ip],
                        detach=True,
                    )
                )
            except Exception:  # noqa: BLE001
                continue
        return procs

    def stop(procs: list[Any]) -> None:
        for proc in procs:
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def run_round(interval: str, size: str) -> dict[str, dict[str, int]]:
        before = counters()
        procs = stimulus(peer_ips, interval, size)
        time.sleep(round_seconds)
        after = counters()
        stop(procs)

        deltas: dict[str, dict[str, int]] = {}
        for iface in set(before) & set(after):
            if iface == "lo":
                continue
            rx = max(0, after[iface][0] - before[iface][0])
            tx = max(0, after[iface][1] - before[iface][1])
            if rx or tx:
                deltas[iface] = {"rx_bytes": rx, "tx_bytes": tx}
        return deltas

    per_round: list[dict[str, dict[str, int]]] = []
    for _ in range(rounds):
        deltas = run_round("0.01", "4000")
        if not deltas:
            deltas = run_round("0.05", "84")
        per_round.append(deltas)

    totals: dict[str, int] = {}
    for deltas in per_round:
        for iface, counters_ in deltas.items():
            totals[iface] = totals.get(iface, 0) + counters_["rx_bytes"] + counters_["tx_bytes"]
    busiest = max(totals, key=lambda iface: totals[iface], default=None)

    rates: list[float] = []
    rx_total = 0
    tx_total = 0
    for deltas in per_round:
        counters_ = deltas.get(busiest, {"rx_bytes": 0, "tx_bytes": 0}) if busiest else {
            "rx_bytes": 0,
            "tx_bytes": 0,
        }
        rx_total += counters_["rx_bytes"]
        tx_total += counters_["tx_bytes"]
        rates.append((counters_["rx_bytes"] + counters_["tx_bytes"]) * 8 / round_seconds / 1_000_000)

    ordered = sorted(rates)
    middle = len(ordered) // 2
    median = (
        ordered[middle]
        if len(ordered) % 2
        else (ordered[middle - 1] + ordered[middle]) / 2
    )
    spread_percent = (
        round((ordered[-1] - ordered[0]) / median * 100, 1)
        if median > 0
        else 0.0
    )

    per_interface: dict[str, dict[str, int]] = {}
    for deltas in per_round:
        for iface, counters_ in deltas.items():
            merged = per_interface.setdefault(iface, {"rx_bytes": 0, "tx_bytes": 0})
            merged["rx_bytes"] += counters_["rx_bytes"]
            merged["tx_bytes"] += counters_["tx_bytes"]

    speed = interface_speed_mbps(client, container_name, busiest)

    return {
        "container": container_name,
        "measured_interface": busiest,
        "per_interface": per_interface,
        "sample_seconds": round(round_seconds, 3),
        "total_seconds": round(round_seconds * rounds, 3),
        "samples": rounds,
        "rx_bytes": rx_total,
        "tx_bytes": tx_total,
        "throughput_mbps": round(median, 3),
        "throughput_min_mbps": round(ordered[0], 3),
        "throughput_max_mbps": round(ordered[-1], 3),
        "throughput_samples_mbps": [round(rate, 3) for rate in rates],
        "spread_percent": spread_percent,
        "utilization_percent": (
            round(min(100.0, median / speed * 100), 3) if speed else None
        ),
        "utilization_basis": (
            "kernel-reported interface speed"
            if speed is not None
            else "not available (kernel reports no interface speed)"
        ),
    }


_IMPAIRMENTS = ("delay", "loss", "jitter", "corrupt", "duplicate", "reorder")


def apply_impairment(
    client, container_name: str, interface: str, **params: float
) -> dict[str, Any]:
    """Apply impairment."""
    container = _container(client, container_name)
    commands: list[list[str]] = []
    errors: list[str] = []

    netem_parts: list[str] = []
    if params.get("delay"):
        netem_parts += ["delay", f"{params['delay']}ms"]
        if params.get("jitter"):
            netem_parts += [f"{params['jitter']}ms"]
    if params.get("loss"):
        netem_parts += ["loss", f"{params['loss']}%"]
    if params.get("corrupt"):
        netem_parts += ["corrupt", f"{params['corrupt']}%"]
    if params.get("duplicate"):
        netem_parts += ["duplicate", f"{params['duplicate']}%"]
    if params.get("reorder"):
        netem_parts += ["reorder", f"{params['reorder']}%"]

    rate = params.get("bandwidth")

    if rate:
        _exec(container, ["tc", "qdisc", "del", "dev", interface, "root"], timeout=10)
        commands.append(
            ["tc", "qdisc", "replace", "dev", interface, "root", "handle", "1:",
             "tbf", "rate", f"{int(rate)}mbit", "burst", "32k", "latency", "400ms"]
        )
        if netem_parts:
            commands.append(
                ["tc", "qdisc", "replace", "dev", interface, "parent", "1:1",
                 "handle", "10:", "netem", *netem_parts]
            )
    elif netem_parts:
        commands.append(
            ["tc", "qdisc", "replace", "dev", interface, "root", "netem", *netem_parts]
        )

    for cmd in commands:
        code, out = _exec(container, cmd, timeout=10)
        if code != 0:
            errors.append(f"{' '.join(cmd)}: {out.strip()}")

    return {
        "container": container_name,
        "interface": interface,
        "applied": bool(commands) and not errors,
        "commands": [" ".join(c) for c in commands],
        "errors": errors,
    }


def clear_impairment(client, container_name: str, interface: str) -> dict[str, Any]:
    """Clear impairment."""
    container = _container(client, container_name)
    cmd = ["tc", "qdisc", "del", "dev", interface, "root"]
    code, out = _exec(container, cmd, timeout=10)
    already_clear = "handle of zero" in out or "No such file" in out
    return {
        "container": container_name,
        "interface": interface,
        "cleared": code == 0 or already_clear,
        "already_clear": already_clear,
        "output": "" if already_clear else out.strip(),
    }


def set_link_state(client, container_name: str, interface: str, up: bool) -> dict[str, Any]:
    """Set link state."""
    container = _container(client, container_name)
    cmd = ["ip", "link", "set", interface, "up" if up else "down"]
    code, out = _exec(container, cmd, timeout=10)
    return {
        "container": container_name,
        "interface": interface,
        "state": "up" if up else "down",
        "ok": code == 0,
        "output": out.strip(),
    }


def collect_all(client=None, include_ospf: bool = True) -> dict[str, Any]:
    """Collect all."""
    client = client or _client()
    lab = discover_lab()
    if not lab["online"]:
        raise LabUnavailable(lab.get("error") or "Lab not running")

    devices = [d for d in lab["devices"] if d["type"] in ("router", "pc")]
    container_map = lab["container_map"]
    ip_index = lab["ip_index"]

    jobs: dict[str, Callable[[], Any]] = {}
    for d in devices:
        name = container_map[d["id"]]
        jobs[f"if:{d['id']}"] = lambda n=name: probe_interfaces(client, n)
        jobs[f"res:{d['id']}"] = lambda n=name: probe_resources(client, n)
        if include_ospf and d["type"] == "router":
            jobs[f"ospf:{d['id']}"] = lambda n=name: probe_ospf(client, n)

    results: dict[str, Any] = {}
    futures = {k: _POOL.submit(fn) for k, fn in jobs.items()}
    for key, fut in futures.items():
        try:
            results[key] = fut.result(timeout=30)
        except Exception as exc:  # noqa: BLE001
            results[key] = {"error": str(exc)}

    return {
        "timestamp": time.time(),
        "lab": {
            "online": lab["online"],
            "device_count": len(lab["devices"]),
            "link_count": len(lab["links"]),
        },
        "devices": {d["id"]: d for d in devices},
        "ips": ip_index,
        "interfaces": {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("if:")},
        "resources": {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("res:")},
        "ospf": {k.split(":", 1)[1]: v for k, v in results.items() if k.startswith("ospf:")},
    }


def measure_path(
    source: str, destination: str, count: int = 5, include_traceroute: bool = True
) -> dict[str, Any]:
    """Measure path."""
    client = _client()
    lab = discover_lab()
    if not lab["online"]:
        raise LabUnavailable(lab.get("error") or "Lab not running")

    container_map = lab["container_map"]
    src, dst = source.upper(), destination.upper()

    if src not in container_map:
        raise LabUnavailable(f"'{source}' is not part of the running lab")

    target_ips = _target_addresses(lab, dst)
    if not target_ips:
        raise LabUnavailable(f"'{destination}' has no IP address in the lab")

    source_container = container_map[src]

    ping: dict[str, Any] | None = None
    target_ip = target_ips[0]
    tried: list[dict[str, Any]] = []

    for candidate in target_ips:
        attempt = probe_ping(client, source_container, candidate, count=count)
        tried.append({"ip": candidate, "reachable": attempt["reachable"]})
        if ping is None or attempt["reachable"]:
            ping, target_ip = attempt, candidate
        if attempt["reachable"]:
            break

    assert ping is not None
    result: dict[str, Any] = {
        "source": src,
        "destination": dst,
        "source_container": source_container,
        "target_ip": target_ip,
        "latency_ms": ping["rtt_avg_ms"],
        "rtt_min_ms": ping["rtt_min_ms"],
        "rtt_max_ms": ping["rtt_max_ms"],
        "jitter_ms": ping["jitter_ms"],
        "packet_loss_percent": ping["loss_percent"],
        "reachable": ping["reachable"],
        "packets_sent": ping["sent"],
        "packets_received": ping["received"],
        "addresses_tried": tried,
        "raw": {"ping": ping},
    }

    if include_traceroute:
        tr = probe_traceroute(client, source_container, target_ip)
        result["hop_count"] = tr["hop_count"]
        result["hops"] = tr["hops"]
        result["raw"]["traceroute"] = tr
    else:
        result["hop_count"] = None

    return result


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
