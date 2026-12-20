"""NetRoute AI API."""

import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Optional

from fastapi import BackgroundTasks, FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

import auth_db
from auth_routes import router as auth_router
from ai_route_service import (
    get_current_topology,
    recommend_route,
    upload_topology,
)
from convergence import measure_convergence
from database import (
    dataset_stats,
    get_training_data,
    init_db,
    record_measurement,
)
from lab_deploy import (
    DeployError,
    deploy,
    deployed_lab_running,
    load_record,
    reapply,
    resolve_plan,
    teardown,
)
from lab_topology import discover_lab, invalidate_discovery
from metrics_collector import (
    LabUnavailable,
    _client,
    apply_impairment,
    clear_impairment,
    collect_all,
    measure_bandwidth,
    measure_path,
    probe_ping,
    set_link_state,
)
from models import (
    ConvergenceRequest,
    DeployRequest,
    ImpairRequest,
    LinkStateRequest,
    LiveAnalyticsRequest,
    MeasureRequest,
    OspfAreaRequest,
    RawPingRequest,
    RouteRecommendationRequest,
    RouteRecommendationResponse,
    RouteSteerRequest,
    TrafficRequest,
    UploadTopologyRequest,
    UploadTopologyResponse,
)
from ospf_ai_service import compare_ospf_vs_ai, invalidate_link_conditions, path_for_method
from route_steer import apply_steer, revert_steer, static_routes, steer_plan  # noqa: F401

logger = logging.getLogger("netroute.dataset")
deploy_logger = logging.getLogger("netroute.deploy")
error_logger = logging.getLogger("netroute.error")

init_db()
auth_db.init_auth_db()
auth_db.purge_expired()

app = FastAPI(
    title="NetRoute AI API",
    version="2.0.0",
    description="Real network telemetry from a live Docker/FRR OSPF lab.",
)


STARTED_AT = time.time()

app.include_router(auth_router)


def validate_topology(topology: dict) -> dict:
    """Validate topology."""
    warnings: list[str] = []
    errors: list[str] = []

    devices = topology.get("devices", [])
    links = topology.get("links", [])

    device_ids = [d["id"] for d in devices]
    if len(device_ids) != len(set(device_ids)):
        errors.append("Duplicate device IDs found")

    for link in links:
        if link["source"] not in device_ids:
            errors.append(f"Link source '{link['source']}' not found in devices")
        if link["target"] not in device_ids:
            errors.append(f"Link target '{link['target']}' not found in devices")

    ip_addresses: dict[str, str] = {}
    for device in devices:
        ip = device.get("ip_address")
        if ip:
            if ip in ip_addresses:
                warnings.append(
                    f"IP conflict: {ip} used by {ip_addresses[ip]} and {device['id']}"
                )
            else:
                ip_addresses[ip] = device["id"]

    connected = {link["source"] for link in links} | {link["target"] for link in links}
    for device in devices:
        if device["id"] not in connected:
            warnings.append(f"Device '{device['id']}' has no connections")

    return {"warnings": warnings, "errors": errors}


def _lab_error(exc: Exception) -> HTTPException:
    """Lab error."""
    return HTTPException(status_code=503, detail=str(exc))


def _first_transit_link_for(source: str, destination: str) -> dict[str, str] | None:
    """First transit link for."""
    from ospf_ai_service import _convergence_link, lab_graph, ospf_rib_path

    try:
        lab = discover_lab()
        if not lab["online"]:
            return None
        src, dst = source.upper(), destination.upper()
        G = lab_graph(lab)
        path = ospf_rib_path(lab, src, dst, graph=G)
        if not path:
            return None
        return _convergence_link(path, lab, src, dst, graph=G)
    except Exception:  # noqa: BLE001 - a failed lookup just means "no link"
        return None


@app.get("/")
def home():
    X, _ = get_training_data()
    lab = discover_lab()
    return {
        "service": "NetRoute AI API",
        "version": "2.0.0",
        "uptime_seconds": round(time.time() - STARTED_AT, 1),
        "training_rows": len(X),
        "lab": {
            "online": lab["online"],
            "devices": len(lab["devices"]),
            "links": len(lab["links"]),
            "error": lab.get("error"),
        },
    }


@app.get("/health")
def health():
    return {"status": "healthy", "service": "NetRoute AI API"}


@app.post("/upload-topology", response_model=UploadTopologyResponse)
def upload_topology_endpoint(request: UploadTopologyRequest):
    """Upload topology endpoint."""
    topology = request.topology.model_dump()
    validation = validate_topology(topology)
    topology_id = upload_topology(topology)
    return UploadTopologyResponse(
        status="success", topology_id=topology_id, validation=validation
    )


@app.post("/api/routing/recommend", response_model=RouteRecommendationResponse)
def route_recommendation(request: RouteRecommendationRequest):
    """Route recommendation."""
    topology_id, topology = get_current_topology()
    if not topology or topology_id != request.topology_id:
        raise HTTPException(
            status_code=404, detail="Topology not found. POST /upload-topology first."
        )

    result = recommend_route(request.source, request.destination)
    if "error" in result:
        raise HTTPException(status_code=400, detail=result["error"])
    return RouteRecommendationResponse(**result)


@app.get("/api/lab/deploy")
def lab_deploy_state():
    """Lab deploy state."""
    record = load_record()
    running = deployed_lab_running()
    return {
        "source": "designer" if running else None,
        "running": running,
        "plan": record["plan"] if record else None,
        "interfaces": record["interfaces"] if record else None,
    }


@app.post("/api/lab/plan")
def lab_deploy_plan(request: DeployRequest):
    """Lab deploy plan."""
    try:
        plan = resolve_plan(request.topology)
    except DeployError as exc:
        deploy_logger.warning("plan refused: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        "ok": True,
        "routers": plan["routers"],
        "links": plan["links"],
        "areas": plan["areas"],
        "interfaces": {},
        "replaced_containers": [],
        "lab_dir": None,
        "notes": plan.get("notes", []),
    }


@app.post("/api/lab/deploy")
def lab_deploy(request: DeployRequest):
    """Lab deploy."""
    try:
        result = deploy(request.topology, wait_seconds=request.wait_seconds)
        invalidate_link_conditions()
        return result
    except DeployError as exc:
        deploy_logger.warning("deploy refused: %s", exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/lab/deploy/teardown")
def lab_deploy_teardown():
    """Lab deploy teardown."""
    from traffic import stop_all as stop_traffic

    try:
        stopped = stop_traffic(_client())
    except Exception:  # noqa: BLE001
        stopped = {"stopped": []}
    result = teardown()
    invalidate_discovery()
    invalidate_link_conditions()
    result["traffic_stopped"] = stopped.get("stopped", [])
    return result


@app.post("/api/lab/reapply")
def lab_reapply():
    """Lab reapply."""
    try:
        result = reapply()
        invalidate_discovery()
        invalidate_link_conditions()
        return result
    except DeployError as exc:
        deploy_logger.warning("re-apply refused: %s", exc)
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/lab/status")
def lab_status():
    """Lab status."""
    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    from lab_topology import adjacency

    adj = adjacency(lab)
    return {
        "online": True,
        "device_count": len(lab["devices"]),
        "link_count": len(lab["links"]),
        "transit_links": sum(1 for l in lab["links"] if l["kind"] == "transit"),
        "lan_links": sum(1 for l in lab["links"] if l["kind"] == "lan"),
        "devices": [
            {
                **d,
                "neighbors": sorted(adj.get(d["id"], [])),
            }
            for d in lab["devices"]
        ],
        "links": lab["links"],
    }


@app.post("/api/lab/ping")
def lab_ping(request: RawPingRequest):
    """Lab ping."""
    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    name = request.device.upper()
    device = next((d for d in lab["devices"] if d["id"] == name), None)
    if not device:
        raise _lab_error(LabUnavailable(f"'{request.device}' is not part of the running lab"))
    if device.get("type") != "router":
        raise _lab_error(
            LabUnavailable(f"{name} is a {device.get('type')}, which has no shell to ping from")
        )

    try:
        result = probe_ping(_client(), device["container"], request.target, count=request.count)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc
    except Exception as exc:  # a bad target must not escape as a 500
        raise _lab_error(LabUnavailable(f"ping failed: {exc}")) from exc

    result["device"] = name
    result["replies"] = _ping_reply_lines(result.get("raw_output") or "")
    result["output"] = result.pop("raw_output", "")
    result.pop("samples", None)
    return result


def _ping_reply_lines(output: str) -> list[str]:
    """Ping reply lines."""
    lines: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        if re.search(r"\bbytes from\b", stripped):
            lines.append(stripped)
        elif re.search(r"Request timeout for icmp_seq", stripped):
            lines.append(stripped)
    return lines


def _training_row(source: str, destination: str, measurement: dict, client) -> None:
    """Training row."""
    from dataset_collector import _congestion_from, _path_cost, _path_queue_state
    from ospf_ai_service import _interface_costs
    from topology_identity import lab_signature

    lab = discover_lab()
    if not lab["online"]:
        return

    src = source.upper()
    dst = destination.upper()
    path = [d["id"] for d in lab["devices"] if d["id"] in (src, dst)]
    try:
        target_ip = measurement.get("target_ip") or lab["ip_index"].get(dst)
        source_container = lab["container_map"].get(src)
        if not target_ip or not source_container:
            return

        before = _path_queue_state(lab, path, client)
        throughput = measure_bandwidth(
            client, source_container, [target_ip], duration=1.5
        )
        after = _path_queue_state(lab, path, client)
    except (LabUnavailable, KeyError):
        return

    congestion, _drops, _errors = _congestion_from(before, after)
    traced = measurement.get("device_path") or []
    if len(traced) >= 2:
        path = traced

    try:
        costs = _interface_costs(client, lab)
    except LabUnavailable:
        costs = {}
    cost = _path_cost(lab, path, costs)

    record_measurement(
        {
            "latency_ms": measurement["latency_ms"],
            "packet_loss_percent": measurement["packet_loss_percent"],
            "bandwidth_mbps": float(throughput["throughput_mbps"]),
            "hop_count": measurement.get("hop_count") or max(1, len(path) - 1),
            "total_cost": cost,
            "congestion_level": congestion,
            "topology_id": f"{src}-{dst}",
            "topology_signature": lab_signature(lab),
        }
    )
    _reset_model_caches()


def _reset_model_caches() -> None:
    from ai_route_service import reset_training_caches as reset_rf_cache
    from dqn_service import reset_training_caches as reset_dqn_cache

    reset_rf_cache()
    reset_dqn_cache()


@app.post("/api/lab/measure")
def lab_measure(request: MeasureRequest):
    """Lab measure."""
    try:
        result = measure_path(
            request.source,
            request.destination,
            count=request.count,
            include_traceroute=not request.skip_traceroute,
        )
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc

    if result["reachable"] and result["latency_ms"] is not None:
        try:
            _training_row(request.source, request.destination, result, _client())
        except Exception:  # noqa: BLE001
            pass

    return result


@app.get("/api/lab/metrics")
def lab_metrics(include_ospf: bool = True):
    """Lab metrics."""
    try:
        return collect_all(include_ospf=include_ospf)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc


@app.post("/api/analytics/live")
def analytics_live(request: LiveAnalyticsRequest):
    """Analytics live."""
    try:
        return compare_ospf_vs_ai(
            request.source,
            request.destination,
            method=request.method,
            packet_count=request.packet_count,
        )
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc


@app.post("/api/lab/route")
def lab_route(request: RouteSteerRequest):
    """Lab route."""
    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    source = request.source.upper()
    destination = request.destination.upper()
    for name, value in (("source", source), ("destination", destination)):
        if value not in lab["ip_index"]:
            raise _lab_error(LabUnavailable(f"'{value}' is not part of the running lab ({name})"))

    src_dev = next((d for d in lab["devices"] if d["id"] == source), None)
    if not src_dev:
        raise _lab_error(LabUnavailable(f"{source} has no container in the lab"))
    container = src_dev["container"]

    dest_ip = lab["ip_index"][destination]

    if not request.apply or request.method == "ospf":
        removed: list[str] = []
        routers: list[str] = []
        for device in lab["devices"]:
            if device.get("type") != "router":
                continue
            try:
                existing = static_routes(device["container"])
            except LabUnavailable as exc:
                raise _lab_error(exc) from exc

            for route in existing:
                if route["prefix"].split("/")[0] != dest_ip:
                    continue
                try:
                    result = revert_steer(
                        device["container"],
                        route["prefix"],
                        route["next_hop"],
                        route["interface"] or "",
                    )
                except LabUnavailable as exc:
                    raise _lab_error(exc) from exc
                removed.append(f"{device['id']}: {result['command']}")
                routers.append(device["id"])

        return {
            "ok": True,
            "applied": False,
            "device": source,
            "container": container,
            "routers": routers,
            "removed": removed,
            "message": (
                f"Removed {len(removed)} static route(s) from "
                f"{', '.join(routers)}; OSPF is forwarding this pair again."
                if removed
                else f"No static route was pinning {destination}; OSPF was already "
                "forwarding it."
            ),
        }

    try:
        path = path_for_method(lab, request.method, source, destination)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc
    if not path:
        raise _lab_error(
            LabUnavailable(
                f"No {request.method} path between {source} and {destination}"
            )
        )

    plan = steer_plan(request.method, path, lab, source, destination)
    if not plan.get("applicable"):
        raise _lab_error(LabUnavailable(plan.get("reason") or "Cannot apply this method."))

    try:
        applied = apply_steer(plan)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc

    routers = sorted({h["device"] for h in plan["hops"]})
    return {
        "ok": True,
        "applied": True,
        "device": source,
        "container": container,
        "routers": routers,
        "plan": plan,
        "commands": applied["commands"],
        "message": (
            f"{' -> '.join(plan['path'])} is now in effect. {len(applied['commands'])} "
            f"static route(s) installed on {', '.join(routers)}; static routes beat "
            "OSPF, so packets follow the "
            f"{request.method} path until you revert."
        ),
    }


@app.post("/api/lab/traffic")
def lab_traffic(request: TrafficRequest):
    """Lab traffic."""
    from metrics_collector import _client
    import traffic as traffic_gen

    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    device = request.device.upper()
    if device not in lab["ip_index"]:
        raise _lab_error(LabUnavailable(f"'{device}' is not part of the running lab"))

    try:
        if request.running:
            return traffic_gen.start(
                _client(), lab, device, interval=request.interval
            )
        return traffic_gen.stop(_client(), device)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc


@app.get("/api/lab/traffic")
def lab_traffic_status():
    """Lab traffic status."""
    import traffic as traffic_gen

    return traffic_gen.status()


@app.get("/api/lab/ospf/areas")
def lab_ospf_areas():
    """Lab ospf areas."""
    from metrics_collector import _client
    from ospf_area import area_inventory

    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    try:
        return area_inventory(_client(), lab)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc


@app.post("/api/lab/ospf/area")
def lab_ospf_area(request: OspfAreaRequest):
    """Lab ospf area."""
    from metrics_collector import _client
    from ospf_area import (
        AreaError,
        apply_move,
        normalise_area,
        preview_move,
        read_router_areas,
    )

    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    device = request.device.upper()
    entry = next(
        (d for d in lab["devices"] if d["id"] == device and d["type"] == "router"),
        None,
    )
    if entry is None:
        raise _lab_error(
            LabUnavailable(f"'{request.device}' is not a router in the running lab")
        )

    client = _client()
    try:
        state = read_router_areas(client, entry["container"])
        state = {"device": device, "container": entry["container"], **state}

        key = _move_key(device, request.interface, request.area)
        target = normalise_area(request.area)

        if request.preview:
            sweep = _sweep_pairs(lab, max_probes=400, max_workers=24)
            reachable = {
                f"{p['source']}|{p['destination']}": p["reachable"]
                for p in sweep["pairs"]
            }
            report = preview_move(state, lab, request.interface, target, reachable)
            _confirmed_area_moves[key] = True
            return {"preview": True, **report}

        if not _confirmed_area_moves.pop(key, False):
            raise AreaError(
                "Preview this change before applying it. Re-send with preview: true, "
                "then apply the same device, interface and area."
            )

        return {"preview": False, **apply_move(client, state, request.interface, target)}
    except AreaError as exc:
        raise _lab_error(exc) from exc


@app.get("/api/lab/routes")
def lab_routes(device: str = "R1"):
    """Lab routes."""
    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    name = device.upper()
    dev = next((d for d in lab["devices"] if d["id"] == name), None)
    if not dev:
        raise _lab_error(LabUnavailable(f"'{device}' is not part of the running lab"))
    try:
        return {
            "device": name,
            "container": dev["container"],
            "routes": static_routes(dev["container"]),
        }
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc


@app.post("/api/lab/bandwidth")
def lab_bandwidth(request: MeasureRequest):
    """Lab bandwidth."""
    from metrics_collector import _client

    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    src = request.source.upper()
    if src not in lab["ip_index"]:
        raise _lab_error(LabUnavailable(f"'{request.source}' is not in the running lab"))

    dst = request.destination.upper()
    if dst and dst in lab["ip_index"]:
        peers = [lab["ip_index"][dst]]
    elif dst:
        raise _lab_error(
            LabUnavailable(f"'{request.destination}' is not in the running lab")
        )
    else:
        peers = [
            lab["ip_index"][l["target"]]
            for l in lab["links"]
            if l["source"] == src and l["target"] in lab["ip_index"]
        ]
    if not peers:
        raise _lab_error(
            LabUnavailable(f"'{request.source}' has no adjacent device to measure against")
        )

    try:
        result = measure_bandwidth(
            _client(), lab["container_map"][src], peers, duration=request.duration
        )
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc

    result["source"] = src
    result["destination"] = dst or "adjacent peers"
    result["peers_pinged"] = peers
    result["reachable"] = result["tx_bytes"] > 0 or result["rx_bytes"] > 0
    if not result["reachable"]:
        result["note"] = (
            f"Nothing was answered by {', '.join(peers)}, so the counters did not move. "
            "That is 0 Mbps measured, not an assumed link speed."
        )
    return result


@app.post("/api/lab/impair")
def lab_impair(request: ImpairRequest):
    """Lab impair."""
    from metrics_collector import _client

    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    container = lab["container_map"].get(request.device.upper())
    if not container:
        raise _lab_error(LabUnavailable(f"'{request.device}' is not in the running lab"))

    try:
        client = _client()
        if request.clear:
            result = clear_impairment(client, container, request.interface)
        else:
            params: dict[str, float] = {}
            for key in ("delay", "loss", "jitter", "corrupt", "duplicate", "reorder", "bandwidth"):
                value = getattr(request, key, None)
                if value:
                    params[key] = float(value)
            if not params:
                raise HTTPException(status_code=400, detail="No impairment parameters supplied")
            result = apply_impairment(client, container, request.interface, **params)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc
    invalidate_link_conditions()
    return result


@app.post("/api/lab/link")
def lab_link(request: LinkStateRequest):
    """Lab link."""
    from metrics_collector import _client

    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    container = lab["container_map"].get(request.device.upper())
    if not container:
        raise _lab_error(LabUnavailable(f"'{request.device}' is not in the running lab"))

    try:
        result = set_link_state(_client(), container, request.interface, up=request.up)
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc
    invalidate_link_conditions()
    return result


@app.post("/api/lab/convergence")
def lab_convergence(request: ConvergenceRequest):
    """Lab convergence."""
    link: dict[str, str] | None = None
    if request.container:
        link = {
            "container": request.container,
            "interface": request.interface or "eth0",
        }
    else:
        link = _first_transit_link_for(request.source, request.destination)
        if link is None:
            raise HTTPException(
                status_code=503,
                detail=(
                    "No transit link on the path between "
                    f"{request.source} and {request.destination} can be tested."
                ),
            )
    try:
        return measure_convergence(
            request.source,
            request.destination,
            link,
            timeout=request.timeout,
        )
    except LabUnavailable as exc:
        raise _lab_error(exc) from exc


@app.get("/api/lab/reachability")
def lab_reachability(
    max_probes: int = Query(default=400, ge=1, le=2000),
    max_workers: int = Query(default=24, ge=1, le=64),
):
    """Lab reachability."""
    lab = discover_lab()
    if not lab["online"]:
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    return _sweep_pairs(lab, max_probes=max_probes, max_workers=max_workers)


def _sweep_pairs(
    lab: dict[str, Any], max_probes: int = 400, max_workers: int = 24
) -> dict[str, Any]:
    """Sweep pairs."""
    ids = [d["id"] for d in lab["devices"]]
    pairs = [(a, b) for i, a in enumerate(ids) for b in ids[i + 1:]][:max_probes]
    workers = max(1, min(int(max_workers), 64))

    def _probe(pair: tuple[str, str]) -> dict[str, Any]:
        a, b = pair
        try:
            m = measure_path(a, b, count=2, include_traceroute=False)
            return {
                "source": a,
                "destination": b,
                "reachable": m["reachable"],
                "latency_ms": m["latency_ms"],
            }
        except LabUnavailable as exc:
            return {"source": a, "destination": b, "reachable": False, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = list(pool.map(_probe, pairs))

    reachable = [r for r in results if r["reachable"]]
    return {
        "probed": len(results),
        "reachable_pairs": len(reachable),
        "pairs": results,
        "examples": [f"{r['source']}->{r['destination']}" for r in reachable[:8]],
    }


@app.get("/api/dataset")
def dataset():
    """Dataset."""
    from ai_route_service import evaluate_random_forest
    from dqn_service import evaluate_dqn

    stats = dataset_stats()
    stats["rf_evaluation"] = evaluate_random_forest()
    stats["dqn_evaluation"] = evaluate_dqn()
    return stats


_collect_lock = threading.Lock()
_collect_running = False


@app.post("/api/dataset/collect")
def dataset_collect(request: LiveAnalyticsRequest, background_tasks: BackgroundTasks):
    """Dataset collect."""
    global _collect_running
    with _collect_lock:
        if _collect_running:
            raise HTTPException(
                status_code=409,
                detail=(
                    "A dataset collection is already running. Wait for it to "
                    "finish before starting another -- two at once would "
                    "install competing impairment on the same interfaces and "
                    "measure each other's shaping."
                ),
            )
        _collect_running = True

    lab = discover_lab()
    if not lab["online"]:
        with _collect_lock:
            _collect_running = False
        raise _lab_error(LabUnavailable(lab.get("error") or "Lab not running"))

    from dataset_collector import PROFILES, collect

    def _run() -> None:
        global _collect_running
        try:
            collect(max_pairs=request.max_pairs, on_progress=_log_dataset_progress)
            _reset_model_caches()
        except Exception:
            logger.exception("dataset collection failed")
        finally:
            with _collect_lock:
                _collect_running = False

    background_tasks.add_task(_run)
    names = ", ".join(profile["name"] for profile in PROFILES)
    return {
        "status": "started",
        "pairs_requested": request.max_pairs,
        "message": (
            f"Measuring up to {request.max_pairs} router pairs across "
            f"{len(PROFILES)} real network conditions ({names})"
        ),
    }


def _log_dataset_progress(message: str) -> None:
    logger.info("dataset collection: %s", message)


_confirmed_area_moves: dict[tuple[str, str, str], bool] = {}


def _move_key(device: str, interface: str, area: str) -> tuple[str, str, str]:
    """Move key."""
    from ospf_area import format_area, normalise_area

    return (device.upper(), interface, format_area(normalise_area(area)))



_DEFAULT_ORIGINS = (
    "http://localhost:5173,http://127.0.0.1:5173,"
    "http://localhost:3000,http://127.0.0.1:3000"
)

_ALLOWED_ORIGINS = [
    origin.strip()
    for origin in (os.environ.get("CORS_ORIGINS") or _DEFAULT_ORIGINS).split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception) -> JSONResponse:
    """Unhandled exception."""
    error_logger.exception("unhandled error on %s %s", request.method, request.url.path)
    headers = {}
    origin = request.headers.get("origin")
    if origin and origin in _ALLOWED_ORIGINS:
        headers["access-control-allow-origin"] = origin
        headers["access-control-allow-credentials"] = "true"
    return JSONResponse(
        status_code=500,
        content={
            "detail": (
                "The server hit an unexpected error while handling this request. "
                "It has been logged; check the backend log for the cause."
            )
        },
        headers=headers,
    )
