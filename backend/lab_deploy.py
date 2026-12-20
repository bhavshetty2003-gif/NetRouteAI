"""Deploy the topology drawn in the designer as a real FRR lab."""

from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import subprocess
import time
from typing import Any

import docker
from docker.errors import DockerException, NotFound

from host_networks import conflict_for, describe, reserved_networks

LAB_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "labs", "current")
COMPOSE_PROJECT = "netrouteai"

COMPOSE_PROJECT_LABEL = "com.docker.compose.project"

_ROUTER_ID = re.compile(r"^r(\d+)$", re.IGNORECASE)

_ROUTER_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

CLASS_A = "A"
CLASS_B = "B"
CLASS_C = "C"

CLASS_PREFIX = {CLASS_A: 8, CLASS_B: 16, CLASS_C: 24}

_CLASS_A_FIRST_OCTET = 10
_CLASS_B_SECOND_OCTET = [16, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31]
_CLASS_C_THIRD_OCTET = list(range(0, 256))

_MAX_SUBNET_ATTEMPTS = 256

DEFAULT_CLASS = CLASS_C

_FIRST_HOST = 2

_SETTLE_SECONDS = 8

_PUSH_SETTLE_SECONDS = 3

DAEMONS = """
zebra=yes
bgpd=no
ospfd=yes
ospf6d=no
ripd=no
ripngd=no
isisd=no
pimd=no
ldpd=no
nhrpd=no
eigrpd=no
babeld=no
sharpd=no
staticd=yes
pbrd=no
bfdd=no
fabricd=no
vrrpd=no

vtysh_enable=yes
zebra_options="-A 127.0.0.1"
ospfd_options="-A 127.0.0.1"
staticd_options="-A 127.0.0.1"
"""

VTYSH_CONF = "service integrated-vtysh-config\nhostname frr\n"

FRR_HEADER = """
frr version 8.4_git
frr defaults traditional
hostname {hostname}
no ipv6 forwarding
service integrated-vtysh-config
!
"""


class DeployError(Exception):
    """Deploy error."""


def _compose(*args: str, cwd: str = LAB_DIR) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(
            ["docker", "compose", "-p", COMPOSE_PROJECT, *args],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired as exc:
        raise DeployError(
            f"docker compose {' '.join(args)} did not finish within "
            f"{int(exc.timeout or 0)}s"
        ) from exc
    except FileNotFoundError as exc:
        raise DeployError(
            "The `docker` command was not found, so no lab can be built."
        ) from exc


def _client() -> docker.DockerClient:
    try:
        return docker.from_env()
    except DockerException as exc:
        raise DeployError(f"Docker daemon unreachable: {exc}") from exc


def _router_name(raw: Any, fallback: str) -> tuple[str, str | None]:
    """Router name."""
    name = str(raw or "").strip()
    if not name:
        return fallback, None
    if _ROUTER_NAME.match(name):
        return name, None

    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-._")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned:
        cleaned = fallback
    if not cleaned[0].isalnum():
        cleaned = f"r-{cleaned}"
    cleaned = cleaned[:64]
    note = (
        f"Router '{_one_line(name)}' is not a valid FRR hostname; it was "
        f"deployed as '{cleaned}'."
    )
    return cleaned, note


def _one_line(text: str) -> str:
    """One line."""
    return re.sub(r"\s+", " ", text).strip()


def _router_id(raw: Any) -> str:
    """Router id."""
    value = str(raw or "").strip()
    if not value:
        return ""
    try:
        return str(ipaddress.IPv4Address(value))
    except ipaddress.AddressValueError as exc:
        raise DeployError(
            f"OSPF router-id '{value}' is not a valid IPv4 address"
        ) from exc


def _generated_router_id(index: int) -> str:
    """Generated router id."""
    if index > 255:
        raise DeployError(
            f"A topology of {index} routers is too large: OSPF router-ids are "
            f"generated from the router's position and only 255 are available"
        )
    return f"{index}.{index}.{index}.{index}"


def resolve_plan(topology: dict[str, Any]) -> dict[str, Any]:
    """Resolve plan."""
    routers_in = topology.get("routers") or topology.get("devices") or []
    links_in = topology.get("links") or []

    routers: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    notes: list[str] = []
    for raw in routers_in:
        device_id = str(raw.get("id") or "").strip()
        if not device_id:
            raise DeployError("A router has no id")
        if str(raw.get("type", "router")).lower() != "router":
            continue
        match = _ROUTER_ID.match(device_id)
        if not match:
            raise DeployError(
                f"Router '{device_id}' cannot be deployed: router ids must look "
                f"like R1, R2, R3 … (got '{device_id}')"
            )
        key = device_id.upper()
        if key in seen_ids:
            raise DeployError(f"Duplicate router id '{device_id}'")
        seen_ids.add(key)
        name, name_note = _router_name(raw.get("name"), key)
        if name_note:
            notes.append(name_note)
        routers.append(
            {
                "id": key,
                "container": f"r{match.group(1)}",
                "name": name,
                "area": _normalise_area(raw.get("area", 0)),
                "router_id": _router_id(raw.get("router_id")),
            }
        )
    if not routers:
        raise DeployError("The topology has no routers to deploy")
    if len(routers) < 2:
        raise DeployError("Deploy needs at least two routers")

    routers.sort(key=lambda r: int(r["container"][1:]))
    for index, router in enumerate(routers, start=1):
        router["router_id"] = router["router_id"] or _generated_router_id(index)

    by_id = {r["id"]: r for r in routers}

    links: list[dict[str, Any]] = []
    used_addresses: dict[str, str] = {}
    used_subnets: set[ipaddress.IPv4Network] = set()

    reserved = reserved_networks(exclude_project=COMPOSE_PROJECT)

    held: list[tuple[ipaddress.IPv4Network, str]] = []
    for raw in links_in:
        supplied_subnet = str(raw.get("subnet") or "").strip()
        supplied_source = str(raw.get("source_ip") or "").strip()
        supplied_target = str(raw.get("target_ip") or "").strip()
        if not (supplied_subnet or supplied_source or supplied_target):
            continue
        label = f"{raw.get('source')}–{raw.get('target')}"
        name = str(raw.get("id") or label)
        subnet = _subnet_from_supplied(supplied_subnet, supplied_source, supplied_target)
        for other, owner in held:
            if subnet.overlaps(other):
                raise DeployError(
                    f"Link {label} claims {subnet}, which overlaps {other} already "
                    f"held by link {owner}"
                )
        held.append((subnet, name))
    for subnet, _ in held:
        used_subnets.add(subnet)

    for index, raw in enumerate(links_in):
        source = str(raw.get("source") or "").upper()
        target = str(raw.get("target") or "").upper()
        if source not in by_id or target not in by_id:
            missing = source if source not in by_id else target
            raise DeployError(
                f"Link {source}–{target} refers to '{missing}', which is not a "
                f"router in this topology"
            )
        if source == target:
            raise DeployError(f"Link {source}–{target} connects a router to itself")

        cost = _clamp_int(raw.get("cost"), default=10, low=1, high=65535)
        area = _normalise_area(
            raw.get("area", raw.get("source_area", by_id[source]["area"]))
        )

        subnet, source_ip, target_ip, address_class, mask = _addresses_for(
            raw, used_subnets, used_addresses, notes, reserved
        )
        _claim(source_ip, source, used_addresses)
        _claim(target_ip, target, used_addresses)

        links.append(
            {
                "id": str(raw.get("id") or f"link{index}"),
                "source": source,
                "target": target,
                "subnet": subnet,
                "mask": mask,
                "address_class": address_class,
                "source_ip": source_ip,
                "target_ip": target_ip,
                "cost": cost,
                "area": area,
                "network": f"n{index:02d}",
            }
        )

    if not links:
        raise DeployError("The topology has no links to deploy")

    orphans = sorted(set(by_id) - {d for l in links for d in (l["source"], l["target"])})
    if orphans:
        raise DeployError(
            f"These routers are not connected to anything: {', '.join(orphans)}"
        )

    primaries: dict[str, str] = {}
    for link in links:
        for router, address in (
            (link["source"], link["source_ip"]),
            (link["target"], link["target_ip"]),
        ):
            best = primaries.get(router)
            if best is None or _address_sort_key(address) < _address_sort_key(best):
                primaries[router] = address
    taken: dict[str, str] = {}
    for router, address in sorted(primaries.items()):
        if address in taken:
            raise DeployError(
                f"{router} and {taken[address]} would both be {address}; each "
                f"router needs a distinct address"
            )
        taken[address] = router
    for router in routers:
        router["ip"] = primaries.get(router["id"])

    return {
        "routers": routers,
        "links": links,
        "areas": sorted({r["area"] for r in routers} | {l["area"] for l in links}),
        "notes": notes,
    }


def _address_sort_key(address: str) -> tuple[int, ...]:
    try:
        return tuple(int(part) for part in str(address).split("."))
    except ValueError:
        return (999, 999, 999, 999)


def _normalise_area(value: Any) -> int:
    try:
        area = int(value)
    except (TypeError, ValueError) as exc:
        raise DeployError(f"'{value}' is not a valid OSPF area (use 0 or higher)") from exc
    if area < 0 or area > 0xFFFFFF:
        raise DeployError(f"OSPF area {area} is out of range")
    return area


def _clamp_int(value: Any, default: int, low: int, high: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def resolve_class(value: Any) -> str:
    """Resolve class."""
    if value is None or value == "":
        return DEFAULT_CLASS
    text = str(value).strip().upper()
    if text in (CLASS_A, CLASS_B, CLASS_C):
        return text
    for letter, bits in CLASS_PREFIX.items():
        if text in (f"CLASS {letter}", f"/{bits}", str(bits), f"CLASS{letter}"):
            return letter
    raise DeployError(
        f"'{value}' is not an address class. Use A (/8), B (/16) or C (/24)."
    )


def mask_for_class(address_class: str) -> str:
    """Mask for class."""
    return str(ipaddress.ip_network(f"0.0.0.0/{CLASS_PREFIX[address_class]}").netmask)


def _bridge_network(subnet: str, addresses: list[str]) -> ipaddress.IPv4Network:
    """Bridge network."""
    network = ipaddress.ip_network(subnet, strict=False)
    if network.prefixlen >= 24:
        return network

    members = [ipaddress.ip_address(a) for a in addresses if a]
    members.append(ipaddress.ip_address(int(network.network_address) + 1))
    for prefix in range(29, network.prefixlen - 1, -1):
        candidate = ipaddress.ip_network((int(network.network_address), prefix))
        if all(address in candidate for address in members):
            return candidate
    return network


def _bridge_pool(subnet: str, addresses: list[str]) -> str:
    """Bridge pool."""
    return str(_bridge_network(subnet, addresses))


def _first_hosts(subnet: ipaddress.IPv4Network) -> tuple[str, str]:
    """First hosts."""
    hosts = subnet.hosts()
    picked: list[ipaddress.IPv4Address] = []
    try:
        for _ in range(_FIRST_HOST + 1):
            picked.append(next(hosts))
    except StopIteration:
        raise DeployError(
            f"{subnet} has too few usable addresses to carry a link"
        ) from None
    return str(picked[_FIRST_HOST - 1]), str(picked[_FIRST_HOST])


def _class_candidates(address_class: str) -> list[ipaddress.IPv4Network]:
    """Class candidates."""
    if address_class == CLASS_A:
        return [ipaddress.ip_network(f"{octet}.0.0.0/8") for octet in range(10, 100)]
    if address_class == CLASS_B:
        return [
            ipaddress.ip_network(f"172.{second}.0.0/16")
            for second in _CLASS_B_SECOND_OCTET
        ]
    return [ipaddress.ip_network(f"192.168.{third}.0/24") for third in _CLASS_C_THIRD_OCTET]


def _addresses_for(
    raw: dict[str, Any],
    used_subnets: set[ipaddress.IPv4Network],
    taken_by: dict,
    notes: list[str] | None = None,
    reserved: list[ipaddress.IPv4Network] | None = None,
) -> tuple[str, str, str, str, str]:
    """Addresses for."""
    supplied_source = str(raw.get("source_ip") or "").strip()
    supplied_target = str(raw.get("target_ip") or "").strip()
    supplied_subnet = str(raw.get("subnet") or "").strip()

    if reserved is None:
        reserved = reserved_networks(exclude_project=COMPOSE_PROJECT)

    supplied_class = ""
    if supplied_source or supplied_target or supplied_subnet:
        subnet = _subnet_from_supplied(supplied_subnet, supplied_source, supplied_target)
        address_class = _class_of(subnet)
        supplied_class = address_class
        if supplied_source or supplied_target:
            source_ip = _in_subnet(
                _to_interface(supplied_source or supplied_target, address_class).ip,
                subnet, supplied_source,
            )
            target_ip = _in_subnet(
                _to_interface(supplied_target or supplied_source, address_class).ip,
                subnet, supplied_target,
            )
        else:
            source_ip, target_ip = _first_hosts(subnet)
        if source_ip == target_ip:
            raise DeployError(
                f"Link {raw.get('source')}–{raw.get('target')}: both ends were "
                f"given the same address {source_ip}"
            )
        clash = conflict_for(_bridge_network(str(subnet), [source_ip, target_ip]), reserved)
        if clash is None:
            used_subnets.add(subnet)
            return str(subnet), source_ip, target_ip, address_class, mask_for_class(address_class)
        if notes is not None:
            notes.append(
                f"Link {raw.get('source')}–{raw.get('target')} was given "
                f"{subnet} — {describe(clash)}. Docker puts a route for every "
                f"bridge network it creates, so that network would have taken "
                f"this machine's own route and left it without a connection. "
                f"The link was given a free address instead."
            )

    address_class = resolve_class(
        raw.get("address_class") or raw.get("ip_class") or supplied_class
    )
    for subnet in _class_candidates(address_class)[:_MAX_SUBNET_ATTEMPTS]:
        if any(subnet.overlaps(taken) for taken in used_subnets):
            continue
        source_ip, target_ip = _first_hosts(subnet)
        if conflict_for(_bridge_network(str(subnet), [source_ip, target_ip]), reserved):
            continue
        used_subnets.add(subnet)
        return (
            str(subnet),
            source_ip,
            target_ip,
            address_class,
            mask_for_class(address_class),
        )
    raise DeployError(
        f"No free Class {address_class} subnet left for the links in this topology"
        + (
            f". Every Class {address_class} subnet is either already in this "
            f"topology or in use by this machine ("
            + ", ".join(str(network) for network in reserved[:4])
            + ")"
            if reserved
            else ""
        )
    )


def _subnet_from_supplied(
    supplied_subnet: str, supplied_source: str, supplied_target: str
) -> ipaddress.IPv4Network:
    if supplied_subnet:
        try:
            return ipaddress.ip_network(supplied_subnet, strict=False)
        except ValueError as exc:
            raise DeployError(f"'{supplied_subnet}' is not a valid subnet") from exc
    first = supplied_source or supplied_target
    try:
        address = ipaddress.ip_interface(first).ip
    except ValueError as exc:
        raise DeployError(f"'{first}' is not a valid IPv4 address") from exc
    return ipaddress.ip_network(f"{address}/{CLASS_PREFIX[_class_of_address(address)]}", strict=False)


def _class_of_address(address: ipaddress.IPv4Address) -> str:
    """Class of address."""
    first = int(str(address).split(".")[0])
    if 1 <= first <= 126:
        return CLASS_A
    if 128 <= first <= 191:
        return CLASS_B
    if 192 <= first <= 223:
        return CLASS_C
    return DEFAULT_CLASS


def _class_of(subnet: ipaddress.IPv4Network) -> str:
    """Class of."""
    for letter, bits in CLASS_PREFIX.items():
        if subnet.prefixlen == bits:
            return letter
    return _class_of_address(subnet.network_address)


def _to_interface(value: str, address_class: str = DEFAULT_CLASS) -> ipaddress.IPv4Interface:
    text = value if "/" in value else f"{value}/{CLASS_PREFIX[address_class]}"
    try:
        return ipaddress.ip_interface(text)
    except ValueError as exc:
        raise DeployError(f"'{value}' is not a valid IPv4 address") from exc


def _in_subnet(address, subnet, supplied: str) -> str:
    if address in subnet and address not in (
        subnet.network_address,
        subnet.broadcast_address,
    ):
        return str(address)
    if supplied:
        raise DeployError(
            f"{supplied} is not a usable host address on subnet {subnet}"
        )
    return str(list(subnet.hosts())[_FIRST_HOST - 1])


def _claim(address: str, owner: str, used: dict[str, str]) -> None:
    if address in used:
        raise DeployError(
            f"{address} is assigned to both {used[address]} and {owner}"
        )
    used[address] = owner


def write_files(plan: dict[str, Any]) -> str:
    """Write files."""
    if os.path.isdir(LAB_DIR):
        shutil.rmtree(LAB_DIR)
    os.makedirs(os.path.join(LAB_DIR, "frr"), exist_ok=True)

    with open(os.path.join(LAB_DIR, "frr", "daemons"), "w") as handle:
        handle.write(DAEMONS)
    with open(os.path.join(LAB_DIR, "frr", "vtysh.conf"), "w") as handle:
        handle.write(VTYSH_CONF)

    for router in plan["routers"]:
        directory = os.path.join(LAB_DIR, router["container"])
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "frr.conf"), "w") as handle:
            handle.write(FRR_HEADER.format(hostname=router["name"]) + "router ospf\n!\n")

    _write_compose(plan)
    return LAB_DIR


def _write_compose(plan: dict[str, Any]) -> None:
    lines: list[str] = ["services:"]
    for router in plan["routers"]:
        container = router["container"]
        router_id = router["id"].upper()
        lines += [
            f"  {container}:",
            "    image: frrouting/frr:latest",
            f"    container_name: {container}",
            "    privileged: true",
            "    command: /usr/lib/frr/docker-start",
            "    volumes:",
            "      - ./frr/daemons:/etc/frr/daemons",
            "      - ./frr/vtysh.conf:/etc/frr/vtysh.conf",
            f"      - ./{container}/frr.conf:/etc/frr/frr.conf",
            "    networks:",
        ]
        for link in plan["links"]:
            if router_id not in (link["source"], link["target"]):
                continue
            address = (
                link["source_ip"] if link["source"] == router_id else link["target_ip"]
            )
            lines += [f"      {link['network']}:", f"        ipv4_address: {address}"]

    lines.append("")
    lines.append("networks:")
    for link in plan["links"]:
        lines += [
            f"  {link['network']}:",
            "    driver: bridge",
            "    ipam:",
            "      config:",
            f"        - subnet: {_bridge_pool(link['subnet'], [link['source_ip'], link['target_ip']])}",
        ]

    with open(os.path.join(LAB_DIR, "docker-compose.yml"), "w") as handle:
        handle.write("\n".join(lines) + "\n")


def _observed_interfaces(client, container: str) -> dict[str, str]:
    try:
        target = client.containers.get(container)
    except NotFound:
        return {}
    try:
        result = target.exec_run(["ip", "-o", "-4", "addr", "show"], demux=True)
    except DockerException:
        return {}
    raw = getattr(result, "output", None)
    if isinstance(raw, (tuple, list)):
        raw = raw[0] if raw else None
    output = raw.decode() if isinstance(raw, bytes) else (raw or "")
    found: dict[str, str] = {}
    for line in output.splitlines():
        parts = line.split()
        if len(parts) < 4:
            continue
        name = parts[1].split("@")[0]
        if name == "lo":
            continue
        found[name] = parts[3].split("/")[0]
    return found


def _wait_for_interfaces(
    client, container: str, deadline: float, settle: float = 1.0
) -> dict[str, str]:
    """Wait for interfaces."""
    seen: dict[str, str] = {}
    while time.time() < deadline:
        seen = _observed_interfaces(client, container)
        if len(seen) >= _expected_interface_count(container, client):
            return seen
        time.sleep(settle)
    return seen


def _expected_interface_count(container: str, client) -> int:
    try:
        networks = client.containers.get(container).network_attrs["Networks"]
    except (NotFound, DockerException, KeyError, AttributeError):
        return 1
    return max(1, len(networks))


def _read_interfaces(client, plan: dict[str, Any], deadline: float) -> dict[str, dict[str, str]]:
    """Read interfaces."""
    readings: dict[str, dict[str, str]] = {}
    for router in plan["routers"]:
        container = router["container"]
        observed = _wait_for_interfaces(client, container, deadline)
        if not observed:
            raise DeployError(
                f"Container '{container}' came up with no IPv4 interface; cannot "
                f"build its OSPF configuration"
            )
        readings[router["id"]] = dict(sorted(observed.items()))
    return readings


def _virtual_links(plan: dict[str, Any]) -> dict[str, list[tuple[int, str]]]:
    routers = plan.get("routers", [])
    by_id = {router["id"]: router for router in routers}
    areas_by_router: dict[str, set[int]] = {router["id"]: set() for router in routers}
    routers_by_area: dict[int, set[str]] = {}

    for link in plan.get("links", []):
        source = link.get("source")
        target = link.get("target")
        if source not in by_id or target not in by_id:
            continue
        area = _area_to_int(link.get("area", 0))
        areas_by_router[source].add(area)
        areas_by_router[target].add(area)
        routers_by_area.setdefault(area, set()).update((source, target))

    backbone = {rid for rid, areas in areas_by_router.items() if 0 in areas}
    pairs: set[tuple[str, int, str]] = set()
    for rid, areas in areas_by_router.items():
        if rid in backbone or len(areas) < 2:
            continue
        for area in sorted(areas):
            if area == 0:
                continue
            peers = sorted(routers_by_area.get(area, set()) & backbone)
            if peers:
                pairs.add((rid, area, peers[0]))

    links: dict[str, list[tuple[int, str]]] = {rid: [] for rid in by_id}
    for rid, area, peer in sorted(pairs):
        links[rid].append((area, by_id[peer]["router_id"]))
        links[peer].append((area, by_id[rid]["router_id"]))
    return {rid: sorted(entries) for rid, entries in links.items()}


def _write_configs(plan: dict[str, Any], readings: dict[str, dict[str, str]]) -> bool:
    """Write configs."""
    by_address = {
        ip: link
        for link in plan["links"]
        for ip in (link["source_ip"], link["target_ip"])
    }
    changed = False
    virtual_links = _virtual_links(plan)

    for router in plan["routers"]:
        container = router["container"]
        observed = readings.get(router["id"], {})

        body = ""
        for iface in sorted(observed, key=_iface_sort_key):
            link = by_address.get(observed[iface])
            if link is None:
                raise DeployError(
                    f"{container}:{iface} holds {observed[iface]}, which no link in "
                    f"the topology claims"
                )
            body += (
                f"interface {iface}\n"
                f" ip ospf area {link['area']}\n"
                f" ip ospf cost {link['cost']}\n"
                f" ip ospf network point-to-point\n"
                f"exit\n!\n"
            )

        ospf = f"router ospf\n ospf router-id {router['router_id']}\n"
        for area, peer_id in virtual_links.get(router["id"], []):
            ospf += f" area {area} virtual-link {peer_id}\n"
        ospf += "exit\n!\n"

        config = FRR_HEADER.format(hostname=router["name"]) + body + ospf
        path = os.path.join(LAB_DIR, container, "frr.conf")
        try:
            with open(path) as handle:
                unchanged = handle.read() == config
        except OSError:
            unchanged = False
        if not unchanged:
            with open(path, "w") as handle:
                handle.write(config)
            changed = True
    return changed


def _area_to_int(text: str) -> int:
    """Area to int."""
    pieces = str(text).strip().split(".")
    try:
        return int(pieces[-1]) if len(pieces) == 4 else int(str(text).strip())
    except ValueError:
        return -1


def _exec_output(result) -> str:
    """Exec output."""
    output = getattr(result, "output", b"") or b""
    if isinstance(output, (tuple, list)):
        output = output[0] if output else b""
    if isinstance(output, bytes):
        return output.decode(errors="replace")
    return str(output)


def _exec_in_container(client, container: str, cmd: list[str], timeout: int = 15):
    """Exec in container."""
    try:
        target = client.containers.get(container)
    except (DockerException, NotFound):
        return None
    try:
        result = target.exec_run(["timeout", "-k", "2", str(int(timeout))] + cmd)
        code = getattr(result, "exit_code", None)
        text = _exec_output(result)
        if code == 127 and "timeout" in text.lower():
            result = target.exec_run(cmd)
            code = getattr(result, "exit_code", None)
            text = _exec_output(result)
        return (code if code is not None else 1), text
    except (DockerException, NotFound):
        return None
    except Exception as exc:  # noqa: BLE001 - docker raises many shapes
        return 1, str(exc)


def _vtysh(client, container: str, commands: list[str]) -> tuple[int, str]:
    """Vtysh."""
    script = "configure terminal\n" + "".join(f"{line}\n" for line in commands) + "end\n"
    shell_command = f"printf '{script}' | vtysh"
    result = _exec_in_container(client, container, ["sh", "-c", shell_command])
    return result if result is not None else (1, "")


def _read_ospf_interfaces(client, container: str) -> dict[str, tuple[str, str]]:
    """Read ospf interfaces."""
    result = _exec_in_container(client, container, ["vtysh", "-c", "show ip ospf interface"])
    text = result[1] if result is not None else ""

    found: dict[str, tuple[str, str]] = {}
    current: str | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.endswith(" is up") or stripped.endswith(" is down"):
            current = stripped.split()[0]
            continue
        if current is None:
            continue
        if "Internet Address" in stripped and "Area" in stripped:
            area = stripped.rsplit("Area", 1)[1].strip()
            found.setdefault(current, (area, ""))
        elif stripped.startswith("Router ID") and current in found:
            pieces = stripped.split(",")
            if len(pieces) >= 3 and "Cost" in pieces[-1]:
                found[current] = (found[current][0], pieces[-1].split("Cost:")[-1].strip())
    return found


def configure(
    plan: dict[str, Any], client, max_attempts: int = 6
) -> dict[str, dict[str, str]]:
    """Configure."""
    readings = _read_interfaces(client, plan, time.time() + 60)

    _write_configs(plan, readings)

    problems: list[str] = []
    virtual_links = _virtual_links(plan)
    for attempt in range(1, max_attempts + 1):
        problems = []
        for router in plan["routers"]:
            container = router["container"]
            observed = readings[router["id"]]

            iface_for_ip = {ip: iface for iface, ip in observed.items()}
            commands: list[str] = ["router ospf", f"ospf router-id {router['router_id']}"]
            for area, peer_id in virtual_links.get(router["id"], []):
                commands.append(f"area {area} virtual-link {peer_id}")
            existing = _read_ospf_interfaces(client, container)

            for link in plan["links"]:
                if router["id"] not in (link["source"], link["target"]):
                    continue
                address = (
                    link["source_ip"] if link["source"] == router["id"] else link["target_ip"]
                )
                iface = iface_for_ip.get(address)
                if iface is None:
                    problems.append(
                        f"{container} has no interface holding {address} "
                        f"(link {link['source']}–{link['target']})"
                    )
                    continue
                commands += [
                    f"interface {iface}",
                    "ip ospf network point-to-point",
                ]
                current = existing.get(iface)
                if current and _area_to_int(current[0]) != int(link["area"]):
                    commands.append("no ip ospf area")
                commands += [
                    f"ip ospf area {link['area']}",
                    f"ip ospf cost {link['cost']}",
                    "exit",
                ]

            code, output = _vtysh(client, container, commands)
            if code != 0 or "%" in output.replace("% ", "", 1):
                problems.append(f"{container}: vtysh rejected the configuration: {output.strip()[:200]}")

        time.sleep(_PUSH_SETTLE_SECONDS)

        applied = {
            router["id"]: _read_ospf_interfaces(client, router["container"])
            for router in plan["routers"]
        }
        _verify_applied(plan, readings, applied, problems)

        if not problems:
            return readings

        if attempt == max_attempts:
            break
        time.sleep(_SETTLE_SECONDS)

    raise DeployError(
        "The generated OSPF configuration did not match the running lab: "
        + "; ".join(problems)
    )


def _verify_applied(
    plan: dict[str, Any],
    readings: dict[str, dict[str, str]],
    applied: dict[str, dict[str, tuple[str, str]]],
    problems: list[str],
) -> None:
    """"""
    by_address = {
        ip: link
        for link in plan["links"]
        for ip in (link["source_ip"], link["target_ip"])
    }
    for router in plan["routers"]:
        container = router["container"]
        observed = readings.get(router["id"], {})
        report = applied.get(router["id"], {})
        for link in plan["links"]:
            if router["id"] not in (link["source"], link["target"]):
                continue
            address = (
                link["source_ip"] if link["source"] == router["id"] else link["target_ip"]
            )
            iface = next((i for i, ip in observed.items() if ip == address), None)
            if iface is None or iface not in report:
                problems.append(
                    f"{container}: link {link['source']}–{link['target']} "
                    f"({address}) is not in OSPF"
                )
                continue
            area, cost = report[iface]
            if _area_to_int(area) != int(link["area"]):
                problems.append(
                    f"{container}:{iface} ({address}) is in area {area}, "
                    f"expected area {link['area']}"
                )
            if cost != str(link["cost"]):
                problems.append(
                    f"{container}:{iface} ({address}) has cost {cost}, "
                    f"expected {link['cost']}"
                )
    if len(by_address) != 2 * len(plan["links"]):
        problems.append("duplicate addresses in the plan")


def _iface_sort_key(name: str) -> tuple[int, str]:
    digits = name[3:] if name.startswith("eth") else ""
    return (int(digits) if digits.isdigit() else 999, name)


def teardown() -> dict[str, Any]:
    """Teardown."""
    compose_file = os.path.join(LAB_DIR, "docker-compose.yml")
    had_files = os.path.isdir(LAB_DIR)
    detail = ""

    if os.path.exists(compose_file):
        result = _compose("down", "--volumes", "--remove-orphans")
        detail = (result.stderr or result.stdout or "").strip()[-400:]
        if result.returncode != 0:
            return {"removed": False, "detail": detail or "docker compose down failed"}

    try:
        _remove_lab_resources(_client())
    except DeployError:
        pass

    if had_files:
        shutil.rmtree(LAB_DIR, ignore_errors=True)

    if not had_files and not detail:
        return {"removed": False, "detail": "no generated lab on disk"}
    return {
        "removed": True,
        "detail": detail or "generated lab, its files and its networks were removed",
    }


def _remove_lab_resources(client) -> list[str]:
    """Remove lab resources."""
    removed: list[str] = []
    label = f"{COMPOSE_PROJECT_LABEL}={COMPOSE_PROJECT}"

    try:
        containers = client.containers.list(all=True, filters={"label": label})
    except DockerException:
        containers = []
    for container in containers:
        try:
            container.remove(force=True)
            removed.append(container.name)
        except DockerException:
            continue

    try:
        networks = client.networks.list(filters={"label": label})
    except DockerException:
        networks = []
    for network in networks:
        try:
            network.remove()
            removed.append(network.name)
        except DockerException:
            continue

    deadline = time.time() + 15.0
    while time.time() < deadline:
        try:
            remaining_containers = client.containers.list(all=True, filters={"label": label})
            remaining_networks = client.networks.list(filters={"label": label})
        except DockerException:
            break
        if not remaining_containers and not remaining_networks:
            break
        time.sleep(0.2)
    return removed


def _wait_for_frr(client, containers: list[str], deadline: float) -> None:
    """Wait for frr."""
    for container in containers:
        while True:
            result = _exec_in_container(client, container, ["vtysh", "-c", "show ip ospf"])
            text = result[1] if result is not None else ""
            if "OSPF Routing Process" in text or "not enabled" in text:
                break
            if time.time() >= deadline:
                raise DeployError(
                    f"{container} did not answer 'show ip ospf' in time; "
                    "FRR never finished starting, so configuring it would be "
                    "silently discarded."
                )
            time.sleep(1.0)


def deployed_lab_running() -> bool:
    try:
        client = _client()
    except DeployError:
        return False
    try:
        names = {
            c.name
            for c in client.containers.list(all=False)
        }
    except DockerException:
        return False
    plan = load_plan()
    if not plan:
        return False
    return all(r["container"] in names for r in plan["routers"])



_CONVERGE_TIMEOUT = 120.0

_CONVERGE_POLL = 2.0

_CONVERGE_SETTLE = 8.0


def _ospf_route_count(client, container: str) -> int:
    """Ospf route count."""
    return _vtysh_count(client, container, "show ip route ospf", _is_ospf_route_line)


def _ospf_neighbour_count(client, container: str) -> int:
    """Ospf neighbour count."""
    return _vtysh_count(client, container, "show ip ospf neighbor", _is_ospf_neighbour_line)


def _vtysh_count(client, container: str, command: str, matcher) -> int:
    """Vtysh count."""
    result = _exec_in_container(client, container, ["vtysh", "-c", command])
    if result is None:
        return -1
    _, text = result
    return sum(1 for line in text.splitlines() if matcher(line))


def _is_ospf_route_line(line: str) -> bool:
    """Is ospf route line."""
    stripped = line.lstrip()
    return stripped.startswith("O") and "[" in stripped and "/" in stripped


def _is_ospf_neighbour_line(line: str) -> bool:
    """Is ospf neighbour line."""
    stripped = line.strip()
    return bool(stripped) and stripped[0].isdigit() and "Full" in stripped


def _expected_adjacency_counts(plan: dict[str, Any]) -> dict[str, int]:
    """Expected adjacency counts."""
    routers = plan.get("routers", [])
    by_id = {r["id"]: r for r in routers}
    degree: dict[str, int] = {r["id"]: 0 for r in routers}
    for link in plan.get("links", []):
        source = link.get("source")
        target = link.get("target")
        if source in degree and target in degree:
            degree[source] += 1
            degree[target] += 1
    return {by_id[rid]["container"]: count for rid, count in degree.items()}


def _expected_route_counts(plan: dict[str, Any]) -> dict[str, int]:
    """Expected OSPF route counts for a fully converged multi-area lab."""
    routers = plan.get("routers", [])
    by_id = {r["id"]: r for r in routers}
    total_links = sum(1 for link in plan.get("links", [])
                      if link.get("source") in by_id and link.get("target") in by_id)
    return {router["container"]: total_links for router in routers}


def wait_for_convergence(
    client, plan: dict[str, Any], timeout: float = _CONVERGE_TIMEOUT
) -> dict[str, Any]:
    """Wait for convergence."""
    routers = plan.get("routers", [])
    containers = [r["container"] for r in routers]
    expected = _expected_adjacency_counts(plan)
    expected_routes = _expected_route_counts(plan)
    started = time.time()
    deadline = started + timeout
    previous: dict[str, int] = {}
    last_change = started
    adjacencies_up_since: float | None = None
    routes: dict[str, int] = {}
    neighbours: dict[str, int] = {}

    while True:
        now = time.time()
        routes = {}
        neighbours = {}
        for container in containers:
            count = _ospf_route_count(client, container)
            if count >= 0:
                routes[container] = count
            nbrs = _ospf_neighbour_count(client, container)
            if nbrs >= 0:
                neighbours[container] = nbrs

        if routes != previous:
            previous = dict(routes)
            last_change = now

        adjacency_ready = (
            bool(containers)
            and len(routes) == len(containers)
            and len(neighbours) == len(containers)
            and all(
                neighbours[container] >= expected.get(container, 0)
                and routes[container] >= expected_routes.get(container, 0)
                for container in containers
            )
        )
        if adjacency_ready and adjacencies_up_since is None:
            adjacencies_up_since = now

        quiet_since = max(last_change, adjacencies_up_since or last_change)
        if adjacency_ready and (now - quiet_since) >= _CONVERGE_SETTLE:
            return {
                "converged": True,
                "waited_seconds": round(now - started, 1),
                "settled_seconds": round(now - quiet_since, 1),
                "routes": routes,
                "neighbours": neighbours,
                "expected_neighbours": expected,
                "expected_routes": expected_routes,
            }

        if now >= deadline:
            return {
                "converged": False,
                "waited_seconds": round(now - started, 1),
                "settled_seconds": round(now - quiet_since, 1),
                "routes": routes,
                "neighbours": neighbours,
                "expected_neighbours": expected,
                "expected_routes": expected_routes,
                "detail": (
                    f"The routers did not finish learning the topology within "
                    f"{timeout:.0f}s. The lab is running, but its routing "
                    "tables may still be settling."
                ),
            }

        time.sleep(_CONVERGE_POLL)


def load_record() -> dict[str, Any] | None:
    """Load record."""
    path = os.path.join(LAB_DIR, "plan.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path) as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) and "plan" in record else None


def load_plan() -> dict[str, Any] | None:
    """Load plan."""
    record = load_record()
    return record["plan"] if record else None


def save_plan(plan: dict[str, Any], assignments: dict[str, dict[str, str]]) -> None:
    with open(os.path.join(LAB_DIR, "plan.json"), "w") as handle:
        json.dump({"plan": plan, "interfaces": assignments}, handle, indent=2)


def _free_container_names(names: list[str], client) -> list[str]:
    """Free container names."""
    removed: list[str] = []
    for name in names:
        try:
            existing = client.containers.get(name)
        except NotFound:
            continue
        except DockerException as exc:
            raise DeployError(f"Could not inspect container '{name}': {exc}") from exc
        try:
            existing.remove(force=True)
            removed.append(name)
        except DockerException as exc:
            raise DeployError(
                f"Container '{name}' is still running and could not be replaced. "
                f"Stop it first ({exc})."
            ) from exc

    deadline = time.time() + 15.0
    while time.time() < deadline:
        present: list[str] = []
        for name in names:
            try:
                client.containers.get(name)
                present.append(name)
            except NotFound:
                continue
            except DockerException:
                break
        if not present:
            break
        time.sleep(0.2)
    return removed


def _check_plan_against_host(
    plan: dict[str, Any], reserved: list[ipaddress.IPv4Network]
) -> None:
    """Check plan against host."""
    for link in plan["links"]:
        pool = _bridge_network(
            str(link["subnet"]), [link["source_ip"], link["target_ip"]]
        )
        clash = conflict_for(pool, reserved)
        if clash is None:
            continue
        raise DeployError(
            f"Link {link['source']}–{link['target']} would use {link['subnet']} "
            f"— {describe(clash)}. Docker adds a route to the host for every "
            f"network it creates, so that link would have taken this machine's "
            f"own route and left it without a connection. Give the link an "
            f"address outside {clash} and deploy again."
        )


def deploy(topology: dict[str, Any], wait_seconds: float = 90.0) -> dict[str, Any]:
    """Deploy."""
    reserved_networks(exclude_project=COMPOSE_PROJECT, refresh=True)

    plan = resolve_plan(topology)

    _check_plan_against_host(
        plan, reserved_networks(exclude_project=COMPOSE_PROJECT)
    )

    client = _client()

    _remove_lab_resources(client)

    write_files(plan)

    replaced = _free_container_names([r["container"] for r in plan["routers"]], client)

    up = _compose("up", "-d")
    if up.returncode != 0:
        raise DeployError(
            "docker compose could not start the lab: "
            + (up.stderr or up.stdout or "").strip()[-500:]
        )

    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if all(
            c.status == "running"
            for c in (client.containers.get(r["container"]) for r in plan["routers"])
        ):
            break
        time.sleep(1.0)
    else:
        raise DeployError("The generated containers did not all reach 'running'")

    save_plan(plan, {})

    _wait_for_frr(client, [r["container"] for r in plan["routers"]], deadline)

    assignments = configure(plan, client)
    save_plan(plan, assignments)

    convergence = wait_for_convergence(client, plan)
    return {
        "ok": True,
        "lab_dir": LAB_DIR,
        "replaced_containers": replaced,
        "routers": [{"id": r["id"], "container": r["container"], "area": r["area"]} for r in plan["routers"]],
        "links": plan["links"],
        "areas": plan["areas"],
        "interfaces": assignments,
        "notes": plan.get("notes", []),
        "convergence": convergence,
    }


def reapply() -> dict[str, Any]:
    """Reapply."""
    plan = load_plan()
    if not plan:
        raise DeployError(
            "No lab has been built from the designer, so there is no "
            "configuration to re-apply. Deploy one first."
        )

    client = _client()

    missing = [
        r["container"]
        for r in plan["routers"]
        if not _container_is_running(client, r["container"])
    ]
    if missing:
        raise DeployError(
            "The lab is not fully up: " + ", ".join(missing) + " "
            + ("is" if len(missing) == 1 else "are") + " not running."
        )

    assignments = configure(plan, client)
    save_plan(plan, assignments)

    convergence = wait_for_convergence(client, plan)

    return {
        "ok": True,
        "lab_dir": LAB_DIR,
        "routers": [
            {"id": r["id"], "container": r["container"], "area": r["area"]}
            for r in plan["routers"]
        ],
        "links": plan["links"],
        "areas": plan["areas"],
        "interfaces": assignments,
        "convergence": convergence,
    }


def _container_is_running(client, name: str) -> bool:
    try:
        return client.containers.get(name).status == "running"
    except Exception:  # noqa: BLE001 - a missing container is simply not running
        return False
