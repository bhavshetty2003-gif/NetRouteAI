"""Read and change OSPF areas on the live lab's interfaces."""

from __future__ import annotations

import re
from typing import Any

from metrics_collector import LabUnavailable, _container, _exec

BACKBONE_AREA = 0

_AREA_FULL = re.compile(r"^\d{1,3}(?:\.\d{1,3}){3}$")
_AREA_INT = re.compile(r"^\d+$")

_ADDR_AREA = re.compile(
    r"Internet Address\s+(?P<addr>[0-9.]+/\d+),\s*"
    r"Broadcast\s+(?P<bcast>[0-9.]+),\s*"
    r"Area\s+(?P<area>[0-9.]+)"
)
_IFACE_HEAD = re.compile(r"^(?P<iface>[A-Za-z][\w./-]*)\s+is\s+(?P<state>.+)$")


class AreaError(LabUnavailable):
    """Area error."""


def normalise_area(area: str | int) -> int:
    """Normalise area."""
    text = str(area).strip()
    if _AREA_INT.match(text):
        return int(text)
    if _AREA_FULL.match(text):
        parts = [int(p) for p in text.split(".")]
        if any(p > 255 for p in parts):
            raise AreaError(f"'{text}' is not a valid OSPF area id")
        return (parts[0] << 24) | (parts[1] << 16) | (parts[2] << 8) | parts[3]
    raise AreaError(f"'{text}' is not a valid OSPF area id")


def format_area(area: int) -> str:
    """Format area."""
    return f"{(area >> 24) & 0xFF}.{(area >> 16) & 0xFF}.{(area >> 8) & 0xFF}.{area & 0xFF}"


def _parse_interfaces(out: str) -> list[dict[str, Any]]:
    """Parse interfaces."""
    interfaces: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for line in out.splitlines():
        stripped = line.strip()
        if not stripped:
            continue

        if not line.startswith((" ", "\t")):
            head = _IFACE_HEAD.match(stripped)
            if head:
                if current:
                    interfaces.append(current)
                current = {
                    "interface": head.group("iface"),
                    "state": head.group("state").strip(),
                    "area": None,
                    "area_dotted": None,
                    "address": None,
                    "network_type": None,
                    "cost": None,
                    "router_id": None,
                }
            elif current:
                current = None
            continue

        if current is None:
            continue

        if stripped.startswith("Internet Address"):
            match = _ADDR_AREA.search(stripped)
            if match:
                current["address"] = match.group("addr")
                area = normalise_area(match.group("area"))
                current["area"] = area
                current["area_dotted"] = format_area(area)
        elif stripped.startswith("Router ID"):
            match = re.search(r"Router ID\s+([0-9.]+)", stripped)
            if match:
                current["router_id"] = match.group(1)
            match = re.search(r"Network Type\s+([A-Za-z0-9-]+)", stripped)
            if match:
                current["network_type"] = match.group(1)
            match = re.search(r"Cost:\s*(\d+)", stripped)
            if match:
                current["cost"] = int(match.group(1))

    if current:
        interfaces.append(current)
    return interfaces


def read_router_areas(client, container_name: str) -> dict[str, Any]:
    """Read router areas."""
    container = _container(client, container_name)
    code, out = _exec(container, ["vtysh", "-c", "show ip ospf interface"], timeout=20)
    if code != 0:
        raise AreaError(
            f"{container_name} did not report its OSPF interfaces: {out.strip()[:200]}"
        )

    interfaces = _parse_interfaces(out)
    areas = sorted({i["area"] for i in interfaces if i["area"] is not None})

    role = "ABR" if len(areas) > 1 else "internal"
    return {
        "router_id": _router_id(out),
        "interfaces": interfaces,
        "areas": areas,
        "areas_dotted": [format_area(a) for a in areas],
        "role": role,
        "backbone": BACKBONE_AREA in areas,
        "operational": code == 0,
    }


def _router_id(out: str) -> str | None:
    match = re.search(r"Router ID\s+([0-9.]+)", out)
    return match.group(1) if match else None


def area_inventory(client, lab: dict[str, Any]) -> dict[str, Any]:
    """Area inventory."""
    routers: list[dict[str, Any]] = []
    errors: list[dict[str, str]] = []

    for device in lab["devices"]:
        if device["type"] != "router":
            continue
        try:
            state = read_router_areas(client, device["container"])
        except AreaError as exc:
            errors.append({"device": device["id"], "error": str(exc)})
            continue
        routers.append({"device": device["id"], "container": device["container"], **state})

    all_areas = sorted({a for r in routers for a in r["areas"]})
    return {
        "backbone_area": BACKBONE_AREA,
        "backbone_dotted": format_area(BACKBONE_AREA),
        "routers": routers,
        "areas": all_areas,
        "areas_dotted": [format_area(a) for a in all_areas],
        "abrs": [r["device"] for r in routers if r["role"] == "ABR"],
        "errors": errors,
    }


def validate_move(state: dict[str, Any], interface: str, target: int) -> None:
    """Validate move."""
    if interface not in {i["interface"] for i in state["interfaces"]}:
        raise AreaError(
            f"{interface} is not an OSPF interface on this router, so it has no area to change"
        )

    current = next(i["area"] for i in state["interfaces"] if i["interface"] == interface)

    if current == target:
        raise AreaError(f"{interface} is already in area {format_area(target)}")

    if target == BACKBONE_AREA:
        raise AreaError(
            "Area 0 is the backbone. It cannot be assigned as a target: a backbone "
            "interface exists because the router borders the backbone, not because "
            "someone renumbered it."
        )

    if current == BACKBONE_AREA:
        raise AreaError(
            f"{interface} is on the backbone (area 0). Moving it into area "
            f"{format_area(target)} would strand this router: non-backbone areas only "
            "learn about other areas through area 0, so its neighbours would lose "
            "every inter-area route. Add an interface in the target area to make "
            "this router an ABR instead."
        )

    if target < 0 or target > 0xFFFFFFFF:
        raise AreaError(f"{format_area(target)} is outside the 32-bit OSPF area range")


def preview_move(
    state: dict[str, Any], lab: dict[str, Any], interface: str, target: int, reachable: dict[str, bool]
) -> dict[str, Any]:
    """Preview move."""
    validate_move(state, interface, target)

    device = state["device"]
    at_risk: list[dict[str, Any]] = []
    for key, ok in reachable.items():
        if not ok:
            continue
        a, _, b = key.partition("|")
        if device not in (a, b):
            continue
        at_risk.append({"source": a, "destination": b, "peer": b if a == device else a})

    moving = next(i for i in state["interfaces"] if i["interface"] == interface)
    was_backbone = state["backbone"]

    return {
        "device": device,
        "interface": interface,
        "from_area": moving["area"],
        "from_area_dotted": moving["area_dotted"],
        "to_area": target,
        "to_area_dotted": format_area(target),
        "address": moving["address"],
        "would_become_abr": not was_backbone and target != BACKBONE_AREA and len(state["areas"]) == 1,
        "was_abr": was_backbone and len(state["areas"]) > 1,
        "at_risk_pairs": sorted(at_risk, key=lambda p: (p["source"], p["destination"])),
        "at_risk_count": len(at_risk),
        "warning": (
            f"{len(at_risk)} pair(s) currently reach each other through {device}. "
            "Moving an interface between areas makes OSPF re-flood summary LSAs, so "
            "those pairs must be re-probed afterwards."
            if at_risk
            else "No currently-reachable pair passes through this router."
        ),
    }


def apply_move(client, state: dict[str, Any], interface: str, target: int) -> dict[str, Any]:
    """Apply move."""
    before = state["interfaces"]
    moving = next(i for i in before if i["interface"] == interface)

    container_name = state["container"]
    container = _container(client, container_name)

    code, out = _exec(
        container,
        [
            "sh",
            "-c",
            (
                f"printf 'configure terminal\\ninterface {interface}\\n"
                f"no ip ospf area\\nip ospf area {target}\\nend\\n' | vtysh"
            ),
        ],
        timeout=20,
    )
    if code != 0:
        raise AreaError(
            f"vtysh refused the area change on {container_name}/{interface}: "
            f"{out.strip()[:300] or 'no output'}"
        )
    if "unknown command" in out.lower() or "% " in out:
        refusal = next(
            (line.strip() for line in out.splitlines() if line.strip().startswith("%")),
            out.strip()[:200],
        )
        raise AreaError(
            f"vtysh refused the area change on {container_name}/{interface}: {refusal}"
        )

    after = read_router_areas(client, container_name)
    landed = next(
        (i for i in after["interfaces"] if i["interface"] == interface), None
    )

    if landed is None or landed["area"] != target:
        actual = landed["area_dotted"] if landed else "not in OSPF"
        raise AreaError(
            f"vtysh accepted the command but {container_name}/{interface} is still in "
            f"area {actual}, not {format_area(target)}. Check that every neighbour "
            "on this link is in the same area, or the interface will not form an adjacency."
        )

    neighbours = [
        line.split()[0]
        for line in _exec(
            container, ["vtysh", "-c", f"show ip ospf neighbor {interface}"], timeout=15
        )[1].splitlines()
        if line.strip() and not line.startswith(("Neighbor ID", " ")) and len(line.split()) > 1
    ]

    return {
        "device": state["device"],
        "interface": interface,
        "from_area": moving["area"],
        "from_area_dotted": moving["area_dotted"],
        "to_area": target,
        "to_area_dotted": format_area(target),
        "role": after["role"],
        "areas_dotted": after["areas_dotted"],
        "adjacent_now": neighbours,
        "message": (
            f"{container_name}/{interface} is now in area {format_area(target)} "
            f"(was {moving['area_dotted']}). {state['device']} is now a {after['role']} "
            f"router in areas {', '.join(after['areas_dotted'])}. "
            + (
                "No neighbour is adjacent on this link yet: OSPF only forms "
                "adjacencies between interfaces in the same area, so the far side "
                "must join this area too. Neighbours also take one dead-timer "
                "interval (40s) to re-form."
                if not neighbours
                else f"Still adjacent to {', '.join(neighbours)}."
            )
        ),
    }