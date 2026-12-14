"""Live discovery of the Docker/FRR OSPF lab."""

from __future__ import annotations

import functools
import ipaddress
import re
import time
from typing import Any

import docker
from docker.errors import DockerException, NotFound

_ROUTER_RE = re.compile(r"^r\d+$", re.IGNORECASE)
_SWITCH_RE = re.compile(r"^(sw|switch)\d+$", re.IGNORECASE)
_PC_RE = re.compile(r"^(pc|host|h)\d+$", re.IGNORECASE)



def _client() -> docker.DockerClient | None:
    try:
        return docker.from_env()
    except DockerException:
        return None


def _device_type(name: str) -> str:
    if _ROUTER_RE.match(name):
        return "router"
    if _SWITCH_RE.match(name):
        return "switch"
    if _PC_RE.match(name):
        return "pc"
    return "host"


def _exec_stdout(result) -> str:
    """Exec stdout."""
    raw = getattr(result, "output", None)
    if isinstance(raw, (tuple, list)):
        raw = raw[0] if raw else None
    if isinstance(raw, bytes):
        return raw.decode()
    return raw or ""


def _interfaces(container) -> dict[str, str]:
    """Interfaces."""
    try:
        output = _exec_stdout(
            container.exec_run(["ip", "-o", "-4", "addr", "show"], demux=True)
        )
    except Exception:
        output = ""

    out: dict[str, str] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        iface = parts[1].split("@")[0]
        addr = parts[3].split("/")[0]
        if iface != "lo":
            out[iface] = addr

    if out:
        return out

    try:
        netattrs = container.attrs["NetworkSettings"]["Networks"]
    except (KeyError, TypeError):
        return out
    for net_name, net in netattrs.items():
        addr = net.get("IPAddress")
        if addr:
            out[f"network:{net_name}"] = addr
    return out


def _shared_networks(client) -> dict[str, dict[str, str]]:
    """Shared networks."""
    shared: dict[str, dict[str, str]] = {}
    try:
        summaries = client.api.networks()
    except DockerException:
        return shared

    for summary in summaries:
        net_id = summary.get("Id")
        if not net_id:
            continue
        try:
            detail = client.api.inspect_network(net_id)
        except (DockerException, NotFound):
            continue

        containers = detail.get("Containers") or {}
        if len(containers) < 2:
            continue

        members = {
            c.get("Name"): (c.get("IPv4Address") or "")
            for c in containers.values()
            if c.get("Name")
        }
        if len(members) >= 2:
            shared[detail.get("Name") or net_id] = members
    return shared


@functools.lru_cache(maxsize=1)
def _cached_discovery(ttl_bucket: int) -> dict[str, Any]:  # pragma: no cover - thin cache
    return _discover()


def discover_lab(ttl: float = 10.0) -> dict[str, Any]:
    """Discover lab."""
    bucket = int(time.time() / max(ttl, 0.001))
    return _cached_discovery(bucket)


def _discover() -> dict[str, Any]:
    client = _client()
    if client is None:
        return {
            "online": False,
            "devices": [],
            "links": [],
            "container_map": {},
            "ip_index": {},
            "error": "Docker daemon unreachable",
        }

    try:
        containers = client.containers.list(all=False)
    except DockerException as exc:
        return {
            "online": False,
            "devices": [],
            "links": [],
            "container_map": {},
            "ip_index": {},
            "error": f"Docker error: {exc}",
        }

    devices: list[dict[str, Any]] = []
    container_map: dict[str, str] = {}
    ip_index: dict[str, str] = {}

    for c in containers:
        name = c.name
        if not (_ROUTER_RE.match(name) or _SWITCH_RE.match(name) or _PC_RE.match(name)):
            continue

        addrs = _interfaces(c)
        device_id = name.upper()
        devices.append(
            {
                "id": device_id,
                "name": name,
                "type": _device_type(name),
                "status": "running" if c.status == "running" else "stopped",
                "container": name,
                "addresses": addrs,
            }
        )
        container_map[device_id] = name
        if addrs:
            ip_index[device_id] = sorted(addrs.items(), key=lambda kv: int(kv[0][2:]) if kv[0][2:].isdigit() else 0)[0][1]

    links: list[dict[str, Any]] = []
    try:
        shared = _shared_networks(client)
    except DockerException:
        shared = {}

    type_by_id = {d["id"]: d["type"] for d in devices}

    for net_name, member_cidrs in sorted(shared.items()):
        present = sorted(
            m for m in member_cidrs if m.upper() in container_map and member_cidrs[m]
        )
        if len(present) < 2:
            continue

        subnet: str | None = None
        for member in present:
            try:
                subnet = str(ipaddress.ip_network(member_cidrs[member], strict=False))
                break
            except ValueError:
                continue
        if subnet is None:
            continue

        kind = (
            "transit"
            if len(present) == 2
            and all(type_by_id.get(m.upper()) == "router" for m in present)
            else "lan"
        )

        for i in range(len(present)):
            for j in range(i + 1, len(present)):
                a, b = present[i], present[j]
                links.append(
                    {
                        "id": f"{net_name}:{a}--{b}",
                        "source": a.upper(),
                        "target": b.upper(),
                        "network": net_name,
                        "subnet": subnet,
                        "kind": kind,
                        "members": [m.upper() for m in present],
                    }
                )

    return {
        "online": bool(devices),
        "devices": sorted(devices, key=lambda d: d["id"]),
        "links": links,
        "container_map": container_map,
        "ip_index": ip_index,
        "error": None if devices else "No lab containers running",
    }


def lab_to_topology(lab: dict[str, Any]) -> dict[str, Any]:
    """Lab to topology."""
    devices = [
        {
            "id": d["id"],
            "type": d["type"],
            "name": d["name"],
            "ip_address": lab["ip_index"].get(d["id"]),
        }
        for d in lab["devices"]
    ]
    links = [
        {
            "source": l["source"],
            "target": l["target"],
            "cost": 10,
            "bandwidth": 1000,
            "latency": 1,
            "loss_probability": 0.0,
        }
        for l in lab["links"]
    ]
    return {"devices": devices, "links": links, "auto_ip": False}


def adjacency(lab: dict[str, Any]) -> dict[str, set[str]]:
    """Adjacency."""
    adj: dict[str, set[str]] = {d["id"]: set() for d in lab["devices"]}
    for link in lab["links"]:
        if link["kind"] != "transit":
            continue
        adj[link["source"]].add(link["target"])
        adj[link["target"]].add(link["source"])
    return adj
