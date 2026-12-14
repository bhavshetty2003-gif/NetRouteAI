"""Continuous background traffic inside the lab, so counters actually move."""

from __future__ import annotations

import threading
import time
from typing import Any

from metrics_collector import LabUnavailable, _container, _exec


class _Generator:
    """Generator."""

    def __init__(self, device: str, container: str, targets: list[str], interval: float):
        self.device = device
        self.container = container
        self.targets = targets
        self.interval = interval
        self.started_at = time.time()
        self.pids: list[int] = []
        self.stopped = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "device": self.device,
            "container": self.container,
            "targets": self.targets,
            "interval_seconds": self.interval,
            "started_at": self.started_at,
            "running_seconds": round(time.time() - self.started_at, 1),
            "pids": self.pids,
            "running": not self.stopped,
        }


_generators: dict[str, _Generator] = {}
_lock = threading.Lock()


def _targets_from_lab(lab: dict[str, Any], device: str) -> list[str]:
    """Targets from lab."""
    peers: list[str] = []
    for link in lab["links"]:
        if link["source"] == device and link.get("kind") == "transit":
            target = link["target"]
        elif link["target"] == device and link.get("kind") == "transit":
            target = link["source"]
        else:
            continue
        address = lab["ip_index"].get(target)
        if address and address not in peers:
            peers.append(address)
    return peers


def start(client, lab: dict[str, Any], device: str, interval: float = 0.2) -> dict[str, Any]:
    """Start."""
    name = device.upper()
    container_name = lab["container_map"].get(name)
    if not container_name:
        raise LabUnavailable(f"'{device}' is not in the running lab")

    targets = _targets_from_lab(lab, name)
    if not targets:
        raise LabUnavailable(
            f"{name} has no directly connected transit neighbour to send traffic to"
        )

    interval = max(0.2, float(interval))

    with _lock:
        existing = _generators.get(name)
        if existing and not existing.stopped:
            _replace(existing, client, container_name, targets, interval)
            return {
                "ok": True,
                "already_running": True,
                "generator": existing.as_dict(),
                "message": (
                    f"Traffic from {name} was already running; retimed to one ping "
                    f"every {interval:g}s."
                ),
            }

        generator = _Generator(name, container_name, targets, interval)
        _replace(generator, client, container_name, targets, interval)
        _generators[name] = generator
        return {
            "ok": True,
            "already_running": False,
            "generator": generator.as_dict(),
            "message": (
                f"{name} is now sending a ping every {interval:g}s to "
                f"{', '.join(targets)}. Interface counters on the traversed links "
                "will advance while it runs."
            ),
        }


def _replace(
    generator: _Generator,
    client,
    container_name: str,
    targets: list[str],
    interval: float,
) -> None:
    """Replace."""
    container = _container(client, container_name)
    generator.targets = targets
    generator.interval = interval

    for pid in generator.pids:
        _exec(container, ["kill", str(pid)], timeout=10)
    generator.pids = []

    pids: list[int] = []
    for address in targets:
        try:
            code, out = _exec(
                container,
                [
                    "sh",
                    "-c",
                    f"ping -i {interval} -W 1 {address} >/dev/null 2>&1 & echo $!",
                ],
                timeout=15,
            )
        except Exception:  # noqa: BLE001 - a dead peer must not abort the rest
            continue
        if code != 0:
            continue
        for line in out.split():
            if line.isdigit():
                pids.append(int(line))
                break

    if not pids:
        raise LabUnavailable(
            f"Could not start a ping loop in {container_name}; no neighbour answered"
        )

    if len(pids) < len(targets):
        for pid in pids:
            _exec(container, ["kill", str(pid)], timeout=10)
        raise LabUnavailable(
            f"Started only {len(pids)} of {len(targets)} traffic flows in "
            f"{container_name}; the lab is left idle rather than half-loaded."
        )

    generator.pids = pids
    generator.started_at = time.time()
    generator.stopped = False


def stop(client, device: str) -> dict[str, Any]:
    """Stop."""
    name = device.upper()
    with _lock:
        generator = _generators.get(name)
        if not generator or generator.stopped:
            return {
                "ok": True,
                "was_running": False,
                "message": f"No traffic generator was running on {name}.",
            }
        _generators.pop(name, None)

    container = _container(client, generator.container)
    killed: list[str] = []
    for pid in generator.pids:
        _exec(container, ["kill", str(pid)], timeout=10)
        killed.append(str(pid))

    generator.stopped = True
    return {
        "ok": True,
        "was_running": True,
        "killed": killed,
        "message": (
            f"Stopped traffic from {name} ({len(killed)} process(es) killed). "
            "Interface counters will hold their final values and stop advancing."
        ),
    }


def stop_all(client) -> dict[str, Any]:
    """Stop all."""
    stopped = []
    for device in list(_generators):
        try:
            result = stop(client, device)
            if result["was_running"]:
                stopped.append(device)
        except LabUnavailable:
            continue
    return {"ok": True, "stopped": stopped}


def status() -> dict[str, Any]:
    """Status."""
    with _lock:
        return {"generators": [g.as_dict() for g in _generators.values()]}
