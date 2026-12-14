"""The IPv4 networks this machine is already using, and the ones it must not."""

from __future__ import annotations

import ipaddress
import os
import socket
import struct
import sys
import time
from typing import Any

_TTL_SECONDS = 60.0

_ROUTE_CACHE: dict[str, Any] = {"at": 0.0, "value": None}
_POOL_CACHE: dict[str, Any] = {"at": 0.0, "value": None}

_FALLBACK_LANS = (
    "192.168.0.0/24",   # the default on most consumer routers
    "192.168.1.0/24",   # and on most of the rest
    "192.168.10.0/24",  # TP-Link and friends
    "192.168.31.0/24",  # Xiaomi/Redmi
    "192.168.42.0/24",  # an Android hotspot, older layout
    "192.168.43.0/24",  # an Android hotspot
    "172.20.10.0/28",   # an iPhone hotspot
    "10.0.0.0/24",      # some hotspots and small office routers
)

_DOCKER_INTERFACE_PREFIXES = ("br-", "docker", "veth", "virbr", "cni", "flannel", "kube")


def _read_text(path: str) -> str:
    try:
        with open(path) as handle:
            return handle.read()
    except OSError:
        return ""


def in_container() -> bool:
    """"""
    if os.path.exists("/.dockerenv"):
        return True
    cgroup = _read_text("/proc/1/cgroup")
    return any(marker in cgroup for marker in ("docker", "containerd", "kubepods", "podman"))


def _parse_route_table(text: str) -> list[tuple[str, ipaddress.IPv4Network]]:
    """Parse route table."""
    order = "<I" if sys.byteorder == "little" else ">I"
    found: list[tuple[str, ipaddress.IPv4Network]] = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 8:
            continue
        iface, destination, _gateway, _flags, _ref, _use, _metric, mask = parts[:8]
        try:
            prefix = int(mask, 16).bit_length()
            address = socket.inet_ntoa(struct.pack(order, int(destination, 16)))
        except (ValueError, struct.error, OSError):
            continue
        if prefix == 0:
            continue
        try:
            network = ipaddress.ip_network(f"{address}/{prefix}", strict=False)
        except ValueError:
            continue
        if network.is_loopback:
            continue
        if iface.lower().startswith(_DOCKER_INTERFACE_PREFIXES):
            continue
        found.append((iface, network))
    return found


def _route_table_text() -> str:
    """Route table text."""
    if not in_container():
        return _read_text("/proc/net/route")
    return _route_table_via_docker()


def _route_table_via_docker() -> str:
    """Route table via docker."""
    client = _docker_client()
    if client is None:
        return ""
    image = _helper_image(client)
    if not image:
        return ""
    try:
        container = client.containers.run(
            image,
            ["/proc/net/route"],
            entrypoint=["cat"],
            network_mode="host",
            detach=True,
        )
    except Exception:
        return ""
    try:
        container.wait(timeout=20)
        raw = container.logs()
    except Exception:
        return ""
    finally:
        try:
            container.remove(force=True)
        except Exception:
            pass
    if isinstance(raw, bytes):
        return raw.decode(errors="replace")
    return str(raw)


def _docker_client():
    try:
        import docker

        return docker.from_env()
    except Exception:
        return None


def _helper_image(client) -> str:
    """Helper image."""
    for name in _own_image_names():
        try:
            container = client.containers.get(name)
        except Exception:
            continue
        try:
            tags = container.image.tags
        except Exception:
            continue
        if tags:
            return tags[0]
    for candidate in ("netrouteai-backend", "frrouting/frr:latest", "alpine:latest", "busybox:latest"):
        try:
            client.images.get(candidate)
        except Exception:
            continue
        return candidate
    return ""


def _own_image_names() -> list[str]:
    """Own image names."""
    names = []
    hostname = socket.gethostname()
    if hostname:
        names.append(hostname)
    from_file = _read_text("/etc/hostname").strip()
    if from_file and from_file not in names:
        names.append(from_file)
    return names


def _read_host() -> tuple[list[ipaddress.IPv4Network], list[dict[str, str]]]:
    """Read host."""
    parsed = _parse_route_table(_route_table_text())
    networks: list[ipaddress.IPv4Network] = []
    details: list[dict[str, str]] = []
    for iface, network in parsed:
        if network in networks:
            continue
        networks.append(network)
        details.append({"network": str(network), "iface": iface})

    if not networks:
        networks = [ipaddress.ip_network(text) for text in _FALLBACK_LANS]
        details = [{"network": text, "iface": "unknown"} for text in _FALLBACK_LANS]
    return networks, details


def host_networks(refresh: bool = False) -> list[ipaddress.IPv4Network]:
    """Host networks."""
    return list(_cached_host(refresh)[0])


def host_network_details(refresh: bool = False) -> list[dict[str, str]]:
    """Host network details."""
    return [dict(entry) for entry in _cached_host(refresh)[1]]


def _cached_host(refresh: bool) -> tuple[list[ipaddress.IPv4Network], list[dict[str, str]]]:
    now = time.time()
    if (
        not refresh
        and _ROUTE_CACHE["value"] is not None
        and now - _ROUTE_CACHE["at"] < _TTL_SECONDS
    ):
        return list(_ROUTE_CACHE["value"]), [dict(entry) for entry in _ROUTE_CACHE["details"]]

    networks, details = _read_host()
    _ROUTE_CACHE["at"] = now
    _ROUTE_CACHE["value"] = list(networks)
    _ROUTE_CACHE["details"] = [dict(entry) for entry in details]
    return networks, details


def docker_pools(
    exclude_project: str | None = None, refresh: bool = False
) -> dict[str, list[ipaddress.IPv4Network]]:
    """Docker pools."""
    now = time.time()
    if (
        not refresh
        and _POOL_CACHE["value"] is not None
        and now - _POOL_CACHE["at"] < _TTL_SECONDS
    ):
        return _filter_pools(_POOL_CACHE["value"], exclude_project)

    client = _docker_client()
    pools: dict[str, dict[str, Any]] = {}
    if client is not None:
        try:
            networks = client.networks.list()
        except Exception:
            networks = []
        for network in networks:
            subnets: list[ipaddress.IPv4Network] = []
            config = (network.attrs.get("IPAM") or {}).get("Config") or []
            for entry in config:
                raw = entry.get("Subnet")
                if not raw:
                    continue
                try:
                    subnets.append(ipaddress.ip_network(raw, strict=False))
                except ValueError:
                    continue
            if not subnets:
                continue
            labels = network.attrs.get("Labels") or {}
            pools[network.name] = {
                "project": labels.get("com.docker.compose.project"),
                "subnets": subnets,
            }

    _POOL_CACHE["at"] = now
    _POOL_CACHE["value"] = pools
    return _filter_pools(pools, exclude_project)


def _filter_pools(
    pools: dict[str, dict[str, Any]], exclude_project: str | None
) -> dict[str, list[ipaddress.IPv4Network]]:
    """Filter pools."""
    return {
        name: list(entry["subnets"])
        for name, entry in pools.items()
        if not (exclude_project and entry.get("project") == exclude_project)
    }


def reserved_networks(
    exclude_project: str | None = None, refresh: bool = False
) -> list[ipaddress.IPv4Network]:
    """Reserved networks."""
    reserved = list(host_networks(refresh=refresh))
    for pools in docker_pools(exclude_project=exclude_project, refresh=refresh).values():
        for subnet in pools:
            if subnet not in reserved:
                reserved.append(subnet)
    return reserved


def conflict_for(
    subnet: ipaddress.IPv4Network, reserved: list[ipaddress.IPv4Network]
) -> ipaddress.IPv4Network | None:
    """Conflict for."""
    for other in reserved:
        if subnet.overlaps(other):
            return other
    return None


def describe(network: ipaddress.IPv4Network) -> str:
    """Describe."""
    for entry in host_network_details():
        if entry["network"] == str(network):
            return f"the network this machine is on ({entry['iface']})"
    return "a subnet another Docker network already holds"


def reset_cache() -> None:
    """Reset cache."""
    _ROUTE_CACHE["at"] = 0.0
    _ROUTE_CACHE["value"] = None
    _ROUTE_CACHE.pop("details", None)
    _POOL_CACHE["at"] = 0.0
    _POOL_CACHE["value"] = None
