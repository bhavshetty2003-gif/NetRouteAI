"""The routing graph, and the metrics that can honestly be derived from it."""

from __future__ import annotations

import networkx as nx

BEHAVIOUR_ATTRIBUTES = ("bandwidth", "latency", "loss_probability")


def edge_key(a: str, b: str) -> frozenset[str]:
    """Edge key."""
    return frozenset((str(a), str(b)))


def build_graph(
    topology: dict, edge_attributes: dict | None = None
) -> nx.Graph:
    """Build graph."""
    G = nx.Graph()
    for device in topology.get("devices") or []:
        G.add_node(device["id"], type=device.get("type", "unknown"))

    for link in topology.get("links") or []:
        attrs: dict[str, float] = {"cost": float(link.get("cost") or 1)}
        for name in BEHAVIOUR_ATTRIBUTES:
            value = link.get(name)
            if value is not None:
                attrs[name] = float(value)
        if edge_attributes:
            attrs.update(edge_attributes.get(edge_key(link["source"], link["target"]), {}))
        G.add_edge(link["source"], link["target"], **attrs)

    return G


def calculate_metrics(G: nx.Graph, path: list[str]) -> dict:
    """Calculate metrics."""
    hop_count = max(0, len(path) - 1)
    total_cost = 0.0
    latencies: list[float] = []
    bandwidths: list[float] = []
    losses: list[float] = []

    for index in range(hop_count):
        edge = G[path[index]][path[index + 1]]
        total_cost += float(edge.get("cost", 1))
        for name, bucket in (
            ("latency", latencies),
            ("bandwidth", bandwidths),
            ("loss_probability", losses),
        ):
            value = edge.get(name)
            if value is not None:
                bucket.append(float(value))

    complete = hop_count > 0
    return {
        "latency": (
            round(sum(latencies), 3) if complete and len(latencies) == hop_count else None
        ),
        "bandwidth": (
            round(min(bandwidths), 3)
            if complete and len(bandwidths) == hop_count
            else None
        ),
        "packet_loss": (
            round(sum(losses) * 100.0, 4)
            if complete and len(losses) == hop_count
            else None
        ),
        "throughput": None,
        "convergence_time": None,
        "hop_count": hop_count,
        "total_cost": total_cost,
    }
