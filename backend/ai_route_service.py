"""AI route recommendation backed by a Random Forest fitted on real measurements."""

from __future__ import annotations

import time
import uuid
from typing import Any

import networkx as nx
from sklearn.ensemble import RandomForestClassifier

from database import get_training_data
from routing_service import build_graph, calculate_metrics
from topology_identity import topology_signature

CURRENT_TOPOLOGY: dict | None = None
CURRENT_TOPOLOGY_ID: str | None = None

_RF_WEIGHT = 0.30
_STATIC_WEIGHTS = {
    "latency": 0.25,
    "bandwidth": 0.25,
    "loss": 0.15,
    "cost": 0.05,
}
_MAX_PATHS = 400

_FIT_TTL_SECONDS = 60.0
_fit_cache: dict[str, dict[str, Any]] = {}


def reset_training_caches() -> None:
    """Clear model and evaluation caches."""
    _fit_cache.clear()
    _eval_cache.clear()


def upload_topology(topology: dict) -> str:
    """Upload topology."""
    global CURRENT_TOPOLOGY, CURRENT_TOPOLOGY_ID
    topology_id = f"topo_{uuid.uuid4().hex[:8]}"
    CURRENT_TOPOLOGY = topology
    CURRENT_TOPOLOGY_ID = topology_id
    return topology_id


def get_current_topology() -> tuple[str | None, dict | None]:
    """Get current topology."""
    return CURRENT_TOPOLOGY_ID, CURRENT_TOPOLOGY


def _cache_key(topology_signature: str | None) -> str:
    return topology_signature or "all"


def _fit_random_forest(
    topology_signature: str | None = None,
) -> tuple[RandomForestClassifier | None, str]:
    """Fit random forest."""
    now = time.monotonic()
    key = _cache_key(topology_signature)
    cached = _fit_cache.setdefault(
        key, {"at": 0.0, "rf": None, "basis": "no training data"}
    )
    if cached["rf"] is not None and now - cached["at"] < _FIT_TTL_SECONDS:
        return cached["rf"], cached["basis"]

    X, y = get_training_data(topology_signature)
    basis = (
        "measured rows collected from this topology"
        if topology_signature
        else "measured rows collected from the lab"
    )
    if not X:
        basis = (
            "no measured rows for this topology"
            if topology_signature
            else "no training data"
        )
        cached.update(at=now, rf=None, basis=basis)
        return None, basis

    rf = RandomForestClassifier(
        n_estimators=100, random_state=42, min_samples_leaf=2, oob_score=False
    )
    rf.fit(X, y)
    cached.update(at=now, rf=rf, basis=basis)
    return rf, basis


_eval_cache: dict[str, dict[str, Any]] = {}


def evaluate_random_forest(topology_signature: str | None = None) -> dict:
    """Evaluate random forest."""
    from sklearn.metrics import accuracy_score, confusion_matrix

    X, y = get_training_data(topology_signature)
    now = time.monotonic()
    key = _cache_key(topology_signature)
    cached = _eval_cache.setdefault(
        key, {"at": 0.0, "rows": -1, "value": None}
    )
    if cached["value"] is not None and cached["rows"] == len(y) and now - cached["at"] < _FIT_TTL_SECONDS:
        return cached["value"]

    labels = ["Low", "Medium", "High"]
    if len(y) < 10 or len(set(y)) < 2:
        value = {
            "available": False,
            "reason": "Need at least 10 measured rows across 2 classes for a held-out evaluation.",
            "measured_rows": len(y),
            "classes_present": sorted(set(y)),
        }
        cached.update(at=now, rows=len(y), value=value)
        return value

    from sklearn.model_selection import train_test_split

    stratify = y if min(y.count(label) for label in set(y)) >= 2 else None
    try:
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=0.3, random_state=42, stratify=stratify
        )
    except ValueError:
        X_train, X_test, y_train, y_test = train_test_split(
            X, y, test_size=0.3, random_state=42, stratify=None
        )
        stratify = None

    if len(set(y_train)) < 2:
        value = {
            "available": False,
            "reason": "The held-out split left only one class in training data.",
            "measured_rows": len(y),
            "classes_present": sorted(set(y)),
        }
        cached.update(at=now, rows=len(y), value=value)
        return value

    rf = RandomForestClassifier(
        n_estimators=100, random_state=42, min_samples_leaf=2, oob_score=False
    )
    rf.fit(X_train, y_train)
    pred = rf.predict(X_test).tolist()

    present_labels = [l for l in labels if l in set(y) or l in set(pred)]
    cm = confusion_matrix(y_test, pred, labels=present_labels)
    accuracy = float(accuracy_score(y_test, pred))

    per_class = {}
    for i, label in enumerate(present_labels):
        tp = int(cm[i][i])
        fp = int(cm[:, i].sum() - tp)
        fn = int(cm[i, :].sum() - tp)
        precision = tp / (tp + fp) if (tp + fp) else 0.0
        recall = tp / (tp + fn) if (tp + fn) else 0.0
        f1 = (2 * precision * recall / (precision + recall)) if (precision + recall) else 0.0
        per_class[label] = {
            "precision": round(precision, 4),
            "recall": round(recall, 4),
            "f1": round(f1, 4),
            "support": int(cm[i, :].sum()),
        }

    value = {
        "available": True,
        "model": "RandomForestClassifier",
        "accuracy": round(accuracy, 4),
        "accuracy_percent": round(accuracy * 100, 2),
        "confusion_matrix": {
            "labels": present_labels,
            "matrix": cm.tolist(),
        },
        "per_class": per_class,
        "train_rows": len(y_train),
        "test_rows": len(y_test),
        "measured_rows": len(y),
        "split": "stratified 70/30" if stratify is not None else "random 70/30 (class too small for stratify)",
        "classes_present": sorted(set(y)),
        "notes": "Evaluated on held-out measured rows from all collected topologies.",
    }
    cached.update(at=now, rows=len(y), value=value)
    return value


def _normalise(values: list[float], higher_is_better: bool) -> list[float]:
    """Normalise."""
    if not values:
        return []
    lo, hi = min(values), max(values)
    if hi == lo:
        return [1.0] * len(values)
    span = hi - lo
    if higher_is_better:
        return [(v - lo) / span for v in values]
    return [(hi - v) / span for v in values]


def path_metric_flags(G: nx.Graph, path: list[str]) -> dict[str, bool]:
    """Which path metrics were actually observed on every hop."""
    flags = {"latency": True, "bandwidth": True, "loss": True, "cost": True}
    watched = (
        ("latency", "latency"),
        ("bandwidth", "bandwidth"),
        ("loss_probability", "loss"),
        ("cost", "cost"),
    )
    for index in range(len(path) - 1):
        edge = G[path[index]][path[index + 1]]
        for attribute, flag in watched:
            if edge.get(attribute) is None:
                flags[flag] = False
    return flags


def extract_path_features(G: nx.Graph, path: list[str]) -> list[float]:
    """Extract path features from observed values; unknown values contribute zero."""
    hop_count = len(path) - 1
    costs: list[float] = []
    bandwidths: list[float] = []
    total_latency = 0.0
    total_loss = 0.0

    for index in range(hop_count):
        edge = G[path[index]][path[index + 1]]
        if edge.get("cost") is not None:
            costs.append(float(edge["cost"]))
        if edge.get("bandwidth") is not None:
            bandwidths.append(float(edge["bandwidth"]))
        if edge.get("latency") is not None:
            total_latency += float(edge["latency"])
        if edge.get("loss_probability") is not None:
            total_loss += float(edge["loss_probability"])

    min_bandwidth = min(bandwidths) if bandwidths else None
    congestion = congestion_estimate(G, path, min_bandwidth, total_loss)
    return [
        total_latency,
        total_loss * 100.0,
        min_bandwidth if min_bandwidth is not None else 0.0,
        float(hop_count),
        sum(costs),
        congestion,
    ]


def congestion_estimate(
    G: nx.Graph, path: list[str], min_bandwidth: float | None, total_loss: float
) -> float:
    """Congestion estimate; unknown bandwidth is not treated as a congested link."""
    costs = [
        float(G[path[index]][path[index + 1]]["cost"])
        for index in range(len(path) - 1)
        if G[path[index]][path[index + 1]].get("cost") is not None
    ]
    parts: list[float] = []
    if costs:
        parts.append((sum(costs) / 100) * 0.3)
    if min_bandwidth is not None:
        parts.append((1 - min(min_bandwidth, 1000) / 1000) * 0.4)
    parts.append(min(total_loss, 1.0) * 10 * 0.3)
    return float(min(1.0, sum(parts)))


def _congestion_quality(rf, features: list[float]) -> tuple[float, float]:
    """Congestion quality."""
    if rf is None:
        return 1.0 - features[5], 0.0

    proba = rf.predict_proba([features])[0]
    classes = list(rf.classes_)
    mapping = {"Low": 1.0, "Medium": 0.5, "High": 0.0}
    weighted = 0.0
    total = 0.0
    for index, label in enumerate(classes):
        weight = mapping.get(str(label), 0.5)
        weighted += proba[index] * weight
        total += proba[index]
    quality = weighted / total if total else 0.5
    top = float(max(proba)) if len(proba) else 0.0
    return quality, top


def rank_paths_dqn(
    G: nx.Graph,
    source: str,
    destination: str,
    topology_signature: str | None = None,
) -> dict:
    """Rank paths dqn."""
    from dqn_service import score_path

    try:
        all_paths = list(nx.all_simple_paths(G, source, destination, cutoff=10))
    except nx.NetworkXNoPath:
        return {"error": f"No path found between {source} and {destination}"}
    if not all_paths:
        return {"error": f"No path found between {source} and {destination}"}
    if len(all_paths) > _MAX_PATHS:
        all_paths = sorted(all_paths, key=len)[:_MAX_PATHS]

    features = [extract_path_features(G, p) for p in all_paths]
    latencies = [f[0] for f in features]
    bandwidths = [f[2] for f in features]
    losses = [f[1] for f in features]
    costs = [f[4] for f in features]

    lat_s = _normalise(latencies, higher_is_better=False)
    bw_s = _normalise(bandwidths, higher_is_better=True)
    loss_s = _normalise(losses, higher_is_better=False)
    cost_s = _normalise(costs, higher_is_better=False)

    basis = "no training data"
    scored = []
    for index, path in enumerate(all_paths):
        q, basis = score_path(features[index], topology_signature)
        quality = (0.55 * q) + (0.15 * lat_s[index]) + (0.15 * bw_s[index]) + (0.10 * loss_s[index]) + (0.05 * cost_s[index])
        flags = path_metric_flags(G, path)
        scored.append({
            "path": path,
            "quality": round(quality, 6),
            "estimated_latency_ms": round(latencies[index], 3) if flags["latency"] else None,
            "estimated_bandwidth_mbps": round(bandwidths[index], 3) if flags["bandwidth"] else None,
            "estimated_packet_loss_percent": round(losses[index], 4) if flags["loss"] else None,
            "total_cost": round(costs[index], 3) if flags["cost"] else None,
            "q_value": round(q, 4),
            "hop_count": len(path) - 1,
        })

    scored.sort(key=lambda s: s["quality"], reverse=True)
    best = scored[0]
    margin = best["quality"] - scored[1]["quality"] if len(scored) > 1 else best["quality"]
    return {
        "best": best,
        "ranking": scored,
        "confidence": int(round(best["q_value"] * 100)),
        "margin": round(margin, 6),
        "model": "DQN (MLP Q-network)",
        "training_basis": basis,
    }


def rank_paths(
    G: nx.Graph,
    source: str,
    destination: str,
    topology_signature: str | None = None,
) -> dict:
    """Rank paths."""
    try:
        all_paths = list(nx.all_simple_paths(G, source, destination, cutoff=10))
    except nx.NetworkXNoPath:
        return {"error": f"No path found between {source} and {destination}"}

    if not all_paths:
        return {"error": f"No path found between {source} and {destination}"}

    if len(all_paths) > _MAX_PATHS:
        all_paths = sorted(all_paths, key=len)[:_MAX_PATHS]

    features = [extract_path_features(G, p) for p in all_paths]

    latencies = [f[0] for f in features]
    bandwidths = [f[2] for f in features]
    losses = [f[1] for f in features]
    costs = [f[4] for f in features]

    lat_s = _normalise(latencies, higher_is_better=False)
    bw_s = _normalise(bandwidths, higher_is_better=True)
    loss_s = _normalise(losses, higher_is_better=False)
    cost_s = _normalise(costs, higher_is_better=False)

    rf, basis = _fit_random_forest(topology_signature)
    cong_s: list[float] = []
    model_probs: list[float] = []
    for feature in features:
        quality, probability = _congestion_quality(rf, feature)
        cong_s.append(quality)
        model_probs.append(probability)

    scored: list[dict] = []
    for index, path in enumerate(all_paths):
        quality = (
            _STATIC_WEIGHTS["latency"] * lat_s[index]
            + _STATIC_WEIGHTS["bandwidth"] * bw_s[index]
            + _STATIC_WEIGHTS["loss"] * loss_s[index]
            + _STATIC_WEIGHTS["cost"] * cost_s[index]
            + _RF_WEIGHT * cong_s[index]
        )
        flags = path_metric_flags(G, path)
        scored.append(
            {
                "path": path,
                "quality": round(quality, 6),
                "estimated_latency_ms": round(latencies[index], 3) if flags["latency"] else None,
                "estimated_bandwidth_mbps": round(bandwidths[index], 3) if flags["bandwidth"] else None,
                "estimated_packet_loss_percent": round(losses[index], 4) if flags["loss"] else None,
                "total_cost": round(costs[index], 3) if flags["cost"] else None,
                "congestion_quality": round(cong_s[index], 4),
                "model_probability": round(model_probs[index], 4),
                "hop_count": len(path) - 1,
            }
        )

    scored.sort(key=lambda s: s["quality"], reverse=True)
    best = scored[0]

    margin = best["quality"] - scored[1]["quality"] if len(scored) > 1 else best["quality"]

    return {
        "best": best,
        "ranking": scored,
        "confidence": int(round(best["model_probability"] * 100)),
        "margin": round(margin, 6),
        "model": "RandomForestClassifier" if rf is not None else "heuristic",
        "training_basis": basis,
    }


def rank_by_cost(G: nx.Graph, source: str, destination: str) -> dict:
    """Rank by cost."""
    try:
        all_paths = list(nx.all_simple_paths(G, source, destination, cutoff=10))
    except nx.NetworkXNoPath:
        return {"error": f"No path found between {source} and {destination}"}
    if not all_paths:
        return {"error": f"No path found between {source} and {destination}"}
    if len(all_paths) > _MAX_PATHS:
        all_paths = sorted(all_paths, key=len)[:_MAX_PATHS]

    costs = [
        sum(
            float(G[path[i]][path[i + 1]].get("cost", 1))
            for i in range(len(path) - 1)
        )
        for path in all_paths
    ]
    cost_s = _normalise(costs, higher_is_better=False)

    scored = [
        {
            "path": path,
            "quality": round(cost_s[index], 6),
            "estimated_latency_ms": None,
            "estimated_bandwidth_mbps": None,
            "estimated_packet_loss_percent": None,
            "total_cost": round(costs[index], 3),
            "congestion_quality": None,
            "model_probability": None,
            "hop_count": len(path) - 1,
        }
        for index, path in enumerate(all_paths)
    ]
    scored.sort(key=lambda s: s["quality"], reverse=True)
    best = scored[0]
    margin = best["quality"] - scored[1]["quality"] if len(scored) > 1 else best["quality"]
    return {
        "best": best,
        "ranking": scored,
        "confidence": 0,
        "margin": round(margin, 6),
        "model": "cost only",
        "training_basis": "not consulted (no lab to measure)",
    }


def _live_graph_for(topology: dict) -> tuple[nx.Graph | None, str, str | None]:
    """Live graph for."""
    from lab_deploy import DeployError, load_plan, resolve_plan
    from lab_topology import discover_lab
    from ospf_ai_service import lab_graph
    from topology_identity import lab_signature

    lab = discover_lab()
    if not lab["online"]:
        return None, "No lab is running, so nothing was measured.", None

    deployed = load_plan()
    if not deployed:
        return None, (
            "The running lab was not built from this canvas, so nothing was measured."
        ), None

    try:
        resolved = resolve_plan(topology)
    except DeployError as exc:
        return None, f"This canvas cannot be deployed as it stands ({exc}), so nothing was measured.", None

    if topology_signature(deployed) != topology_signature(resolved):
        return None, (
            "The running lab was built from a different version of this canvas, "
            "so nothing was measured."
        ), None

    graph = lab_graph(lab)
    return graph, "Measured on the running lab.", lab_signature(lab)


def _measure_route(source: str, destination: str) -> dict | None:
    """Measure route."""
    from metrics_collector import (
        LabUnavailable,
        _client,
        measure_bandwidth,
        measure_path,
    )
    from lab_topology import discover_lab

    try:
        result = measure_path(source, destination, count=12, include_traceroute=True)
    except LabUnavailable:
        return None
    if not result.get("reachable"):
        return None

    ping = (result.get("raw") or {}).get("ping") or {}
    measured: dict[str, Any] = {
        "latency_ms": result.get("latency_ms"),
        "jitter_ms": result.get("jitter_ms"),
        "packet_loss_percent": result.get("packet_loss_percent"),
        "hop_count": result.get("hop_count"),
        "packets_sent": result.get("packets_sent"),
        "packets_received": result.get("packets_received"),
        "command": ping.get("command"),
        "throughput_mbps": None,
        "measured_interface": None,
    }

    try:
        lab = discover_lab()
        target_ip = result.get("target_ip")
        container = lab["container_map"].get(source.upper())
        if target_ip and container:
            bandwidth = measure_bandwidth(_client(), container, [target_ip], duration=2.0)
            measured["throughput_mbps"] = bandwidth.get("throughput_mbps")
            measured["measured_interface"] = bandwidth.get("measured_interface")
    except LabUnavailable:
        pass

    return measured


def recommend_route(source: str, destination: str) -> dict:
    """Recommend route."""
    if CURRENT_TOPOLOGY is None:
        return {"error": "No topology uploaded. POST /upload-topology first."}

    topology = CURRENT_TOPOLOGY
    source, destination = str(source).upper(), str(destination).upper()

    live_graph, note, signature = _live_graph_for(topology)
    using_lab = live_graph is not None
    G = live_graph if live_graph is not None else build_graph(topology)

    if source not in G or destination not in G:
        return {
            "error": (
                f"Source '{source}' or destination '{destination}' not found in "
                + ("the running lab" if using_lab else "topology")
            )
        }

    ranked = (
        rank_paths(G, source, destination, signature)
        if using_lab
        else rank_by_cost(G, source, destination)
    )
    if "error" in ranked:
        return ranked

    best = ranked["best"]
    path = best["path"]
    metrics = calculate_metrics(G, path)

    measured = _measure_route(source, destination) if using_lab else None
    if measured:
        metrics["latency"] = measured["latency_ms"]
        metrics["packet_loss"] = measured["packet_loss_percent"]
        metrics["throughput"] = measured["throughput_mbps"]
        if measured.get("hop_count") is not None:
            metrics["hop_count"] = measured["hop_count"]

    return {
        "algorithm": "random_forest" if using_lab else "cost",
        "best_route": path,
        "path": path,
        "latency": metrics["latency"],
        "confidence": ranked["confidence"],
        "hop_count": metrics["hop_count"],
        "total_cost": int(best["total_cost"]),
        "metrics": metrics,
        "model": ranked["model"],
        "quality_score": best["quality"],
        "margin": ranked["margin"],
        "measurement_basis": "live lab" if using_lab else "canvas topology",
        "measurement_note": note,
        "training_basis": ranked["training_basis"],
        "measured": measured,
        "path_ranking": [
            {
                "path": s["path"],
                "quality": s["quality"],
                "estimated_latency_ms": s["estimated_latency_ms"],
                "estimated_bandwidth_mbps": s["estimated_bandwidth_mbps"],
                "estimated_packet_loss_percent": s["estimated_packet_loss_percent"],
                "total_cost": s["total_cost"],
                "hop_count": s["hop_count"],
            }
            for s in ranked["ranking"]
        ],
    }
