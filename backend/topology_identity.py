"""Stable identity for a drawn, deployed or discovered topology."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def _device_id(value: Any) -> str:
    return str(value or "").strip().upper()


def _number(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def topology_signature(topology: dict[str, Any]) -> str:
    """Fingerprint the router set and transit links that affect routing.

    Device names alone are not an identity: two different networks can both
    contain R1 and R2. Areas, link endpoints, costs and areas are included so
    a reused name in another layout stays a different network.
    """
    raw_devices = topology.get("routers") or topology.get("devices") or []
    routers: dict[str, int] = {}
    for device in raw_devices:
        device_id = _device_id(device.get("id"))
        if not device_id or str(device.get("type", "router")).lower() != "router":
            continue
        routers[device_id] = _number(device.get("area", device.get("ospfArea", 0)))

    raw_links = topology.get("links") or topology.get("cables") or []
    links: list[dict[str, Any]] = []
    for link in raw_links:
        source = _device_id(link.get("source", link.get("fromDeviceId")))
        target = _device_id(link.get("target", link.get("toDeviceId")))
        if source not in routers or target not in routers or source == target:
            continue
        area = _number(
            link.get("area", link.get("ospfArea", routers[source])),
            routers[source],
        )
        links.append(
            {
                "endpoints": sorted((source, target)),
                "cost": _number(link.get("cost", 10), 10),
                "area": area,
            }
        )

    payload = {
        "routers": [{"id": key, "area": routers[key]} for key in sorted(routers)],
        "links": sorted(
            links,
            key=lambda link: (
                link["endpoints"],
                link["cost"],
                link["area"],
            ),
        ),
    }
    return _hash(payload)


def _hash(payload: dict[str, Any]) -> str:
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return f"topo_{hashlib.sha256(canonical.encode()).hexdigest()[:12]}"


def discovered_signature(lab: dict[str, Any]) -> str:
    """Fingerprint the running lab when no deployed plan is available."""
    routers = sorted(
        device["id"]
        for device in lab.get("devices", [])
        if _device_id(device.get("id")) and str(device.get("type", "router")).lower() == "router"
    )
    seen: set[str] = set()
    links: list[dict[str, Any]] = []
    for link in lab.get("links", []):
        if link.get("kind") != "transit":
            continue
        entry = {
            "endpoints": sorted((link["source"], link["target"])),
            "subnet": str(link.get("subnet") or ""),
            "network": str(link.get("network") or ""),
            "cost": link.get("cost"),
            "area": link.get("area"),
        }
        key = json.dumps(entry, sort_keys=True)
        if key not in seen:
            seen.add(key)
            links.append(entry)
    links.sort(key=lambda link: (link["endpoints"], link["subnet"], link["network"]))
    return _hash({"routers": routers, "links": links})


def lab_signature(lab: dict[str, Any]) -> str:
    """Use the deployed plan when it describes this lab, otherwise discovery."""
    from lab_deploy import load_plan

    plan = load_plan()
    if plan:
        planned = {
            _device_id(router.get("id"))
            for router in (plan.get("routers") or [])
        }
        discovered = {
            device["id"]
            for device in lab.get("devices", [])
            if device.get("type") == "router"
        }
        planned_links = sorted(
            tuple(sorted(
                (
                    str(link.get("source", "")).upper(),
                    str(link.get("target", "")).upper(),
                )
            ))
            for link in plan.get("links", [])
        )
        discovered_links = sorted(
            tuple(sorted((link["source"], link["target"])))
            for link in lab.get("links", [])
            if link.get("kind") == "transit"
        )
        if planned == discovered and planned_links == discovered_links:
            return topology_signature(plan)
    return discovered_signature(lab)
