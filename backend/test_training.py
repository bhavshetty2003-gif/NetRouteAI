#!/usr/bin/env python3
"""Verify the data and routing claims made by the product."""

import os
import random
import sys
import tempfile
import warnings

sys.path.insert(0, os.path.dirname(__file__))

import networkx as nx
from sklearn.exceptions import ConvergenceWarning

import ai_route_service
import database
import dqn_service
from database import dataset_stats, get_training_data, init_db
from topology_identity import discovered_signature, topology_signature
from ai_route_service import rank_by_cost, rank_paths, rank_paths_dqn
from lab_deploy import _expected_route_counts, _virtual_links
from topology_identity import discovered_signature
from database import record_measurement
from routing_service import build_graph, calculate_metrics

warnings.filterwarnings("ignore", category=ConvergenceWarning)

FAILURES: list[str] = []
_ORIGINAL_DB_PATH = database.DB_PATH
_TEMP_DB_PATHS: list[str] = []


def check(condition: bool, message: str) -> None:
    if condition:
        print(f"  ok    {message}")
    else:
        print(f"  FAIL  {message}")
        FAILURES.append(message)


def reset() -> str:
    handle, path = tempfile.mkstemp(prefix="netrouteai-test-", suffix=".db")
    os.close(handle)
    database.DB_PATH = path
    _TEMP_DB_PATHS.append(path)
    ai_route_service.reset_training_caches()
    dqn_service.reset_training_caches()
    init_db()
    return path


def seed_rows(signature: str, count: int = 120, seed: int = 7) -> None:
    rng = random.Random(seed)
    classes = ("Low", "Medium", "High")
    for index in range(count):
        label = classes[index % len(classes)]
        if label == "Low":
            latency = rng.uniform(0.1, 10)
            loss = rng.uniform(0, 0.8)
            bandwidth = rng.uniform(500, 1000)
            congestion = rng.uniform(0, 0.25)
        elif label == "Medium":
            latency = rng.uniform(10, 30)
            loss = rng.uniform(0.5, 4)
            bandwidth = rng.uniform(100, 600)
            congestion = rng.uniform(0.3, 0.8)
        else:
            latency = rng.uniform(30, 200)
            loss = rng.uniform(3, 10)
            bandwidth = rng.uniform(1, 200)
            congestion = rng.uniform(0.7, 1)
        database.insert_network_metrics(
            latency, loss, bandwidth, 3, 30, congestion, label,
            topology_id="R1-R9", topology_type="lab",
            topology_signature=signature,
        )


def test_measured_only() -> None:
    print("\n" + "=" * 68)
    print("Training data contains measured rows only")
    print("=" * 68)

    reset()
    conn = database.get_db()
    conn.execute(
        "INSERT INTO network_metrics "
        "(timestamp, latency_ms, packet_loss_percent, bandwidth_mbps, hop_count, "
        "link_cost, congestion_level, label, origin) "
        "VALUES ('old', 1, 0, 100, 2, 10, 0.1, 'Low', 'synthetic')"
    )
    conn.commit()
    conn.close()

    X, y = get_training_data()
    check((X, y) == ([], []), "a raw synthetic row is not training data")
    stats = dataset_stats()
    check(stats["synthetic"] == 1, "dataset stats still see a raw synthetic row before cleanup")

    init_db()
    conn = database.get_db()
    origins = [r["origin"] for r in conn.execute("SELECT origin FROM network_metrics")]
    conn.close()
    check(origins == [], "startup deletes synthetic rows from the database")
    check(dataset_stats()["synthetic"] == 0, "dataset stats report zero synthetic rows after cleanup")

    seed_rows("topo_a", 6)
    conn = database.get_db()
    conn.execute(
        "INSERT INTO network_metrics "
        "(timestamp, latency_ms, packet_loss_percent, bandwidth_mbps, hop_count, "
        "link_cost, congestion_level, label, origin) "
        "VALUES ('old', 1, 0, 100, 2, 10, 0.1, 'High', 'synthetic')"
    )
    conn.commit()
    conn.close()
    X, y = get_training_data()
    check(len(X) == 6 and set(y) <= {"Low", "Medium", "High"}, "only measured rows are returned")


def test_no_fallback() -> None:
    print("\n" + "=" * 68)
    print("No model is invented when a topology has no measured rows")
    print("=" * 68)

    reset()
    rf, rf_basis = ai_route_service._fit_random_forest("missing")
    dqn, dqn_basis = dqn_service._fit("missing")
    check(rf is None and dqn is None, "neither model fits without measured rows")
    check(
        "no measured rows" in rf_basis and "no measured rows" in dqn_basis,
        "both models say the topology has no measured rows",
    )

    G = nx.Graph()
    G.add_edge("S", "A", cost=5, latency=0.2, bandwidth=1000, loss_probability=0)
    G.add_edge("A", "D", cost=5, latency=0.2, bandwidth=1000, loss_probability=0)
    ranked = rank_paths(G, "S", "D", "missing")
    check(ranked["model"] == "heuristic", "RF ranking falls back to labelled heuristics")
    check("no measured rows" in ranked["training_basis"], "RF ranking explains the scope")


def test_topology_scope() -> None:
    print("\n" + "=" * 68)
    print("Measurements are scoped to the whole topology")
    print("=" * 68)

    reset()
    seed_rows("topo_a", 12, seed=11)
    seed_rows("topo_b", 7, seed=13)
    database.insert_network_metrics(
        1, 0, 100, 2, 10, 0.1, "Low", topology_signature=None
    )

    X_a, y_a = get_training_data("topo_a")
    X_b, y_b = get_training_data("topo_b")
    X_all, y_all = get_training_data()
    check(len(X_a) == 12 and len(X_b) == 7, "each fingerprint returns only its own rows")
    check(len(X_all) == 20, "unscoped rows stay available to global dataset statistics")

    ai_route_service.reset_training_caches()
    dqn_service.reset_training_caches()
    rf, rf_basis = ai_route_service._fit_random_forest("topo_a")
    dqn, dqn_basis = dqn_service._fit("topo_a")
    check(rf is not None and dqn is not None, "both models fit from the scoped rows")
    check(
        "this topology" in rf_basis and "this topology" in dqn_basis,
        "model basis states that rows came from this topology",
    )

    stats = dataset_stats()
    check(stats["topologies"] == 2, "dataset stats count two tagged topologies")
    check(stats["unscoped_measured"] == 1, "dataset stats count unscoped legacy rows")


def test_topology_identity() -> None:
    print("\n" + "=" * 68)
    print("Reused names are not treated as one network")
    print("=" * 68)

    two = {
        "devices": [{"id": "R1", "type": "router"}, {"id": "R2", "type": "router"}],
        "links": [{"source": "R1", "target": "R2", "cost": 10, "area": 0}],
    }
    three = {
        "devices": [
            {"id": "R1", "type": "router"},
            {"id": "R2", "type": "router"},
            {"id": "R3", "type": "router"},
        ],
        "links": [
            {"source": "R1", "target": "R2", "cost": 10, "area": 0},
            {"source": "R2", "target": "R3", "cost": 10, "area": 0},
        ],
    }
    reordered = {
        "devices": list(reversed(three["devices"])),
        "links": [dict(link) for link in reversed(three["links"])],
    }
    first = topology_signature(two)
    second = topology_signature(three)
    check(first != second, "R1/R2 alone and R1/R2/R3 have different fingerprints")
    check(
        topology_signature(reordered) == second,
        "the same topology keeps its fingerprint when items are reordered",
    )

    lab_a = {
        "devices": [{"id": "R1", "type": "router"}, {"id": "R2", "type": "router"}],
        "links": [{
            "source": "R1", "target": "R2", "kind": "transit",
            "subnet": "192.168.10.0/24", "network": "net-a",
        }],
    }
    lab_b = {
        "devices": [{"id": "R1", "type": "router"}, {"id": "R2", "type": "router"}],
        "links": [{
            "source": "R1", "target": "R2", "kind": "transit",
            "subnet": "192.168.11.0/24", "network": "net-b",
        }],
    }
    check(
        discovered_signature(lab_a) != discovered_signature(lab_b),
        "two labs with the same names but different links stay separate",
    )


def test_unknown_metrics_are_absent() -> None:
    print("\n" + "=" * 68)
    print("A link that was never measured produces no metric")
    print("=" * 68)

    topology = {
        "devices": [
            {"id": "R1", "type": "router"},
            {"id": "R2", "type": "router"},
        ],
        "links": [{"source": "R1", "target": "R2", "cost": 10}],
    }
    edge = build_graph(topology)["R1"]["R2"]
    check("bandwidth" not in edge, "no bandwidth was invented for the link")
    check("latency" not in edge, "no latency was invented for the link")
    check("loss_probability" not in edge, "no loss was invented for the link")
    check(edge["cost"] == 10, "the cost the designer set is kept")

    metrics = calculate_metrics(build_graph(topology), ["R1", "R2"])
    check(metrics["latency"] is None, "the latency is absent rather than 10 ms")
    check(metrics["bandwidth"] is None, "the bandwidth is absent rather than 100 Mbps")
    check(metrics["packet_loss"] is None, "the loss is absent rather than 1%")
    check(metrics["throughput"] is None, "throughput is never derived from a graph")
    check(metrics["convergence_time"] is None, "convergence is never derived from a graph")
    check(metrics["hop_count"] == 1, "the hop count is real")
    check(metrics["total_cost"] == 10, "the total cost is real")


def test_cost_ranking() -> None:
    print("\n" + "=" * 68)
    print("With no lab, the cheapest path by the drawn cost is chosen")
    print("=" * 68)

    topology = {
        "devices": [
            {"id": "R1", "type": "router"},
            {"id": "R2", "type": "router"},
            {"id": "R3", "type": "router"},
        ],
        "links": [
            {"source": "R1", "target": "R2", "cost": 10},
            {"source": "R2", "target": "R3", "cost": 10},
            {"source": "R1", "target": "R3", "cost": 50},
        ],
    }
    ranked = rank_by_cost(build_graph(topology), "R1", "R3")
    check("error" not in ranked, "a route was found")
    check(ranked["best"]["path"] == ["R1", "R2", "R3"], "the cheaper of the two paths won")
    check(ranked["confidence"] == 0, "no confidence is claimed without a model")
    check(ranked["best"]["estimated_latency_ms"] is None, "no latency is estimated without a lab")


def test_discovered_signature_handles_link_dicts() -> None:
    print("\n" + "=" * 68)
    print("Discovered labs fingerprint transit links, costs and areas")
    print("=" * 68)

    lab = {
        "devices": [
            {"id": "R1", "type": "router"},
            {"id": "R2", "type": "router"},
        ],
        "links": [
            {
                "kind": "transit",
                "source": "R1",
                "target": "R2",
                "subnet": "192.168.1.0/24",
                "network": "n01",
                "cost": 10,
                "area": 0,
            }
        ],
    }
    signature = discovered_signature(lab)
    check(signature.startswith("topo_"), "discovered lab has a stable fingerprint")
    check(signature == discovered_signature(lab), "repeated discovery gives the same fingerprint")


def test_non_backbone_areas_get_virtual_links() -> None:
    print("\n" + "=" * 68)
    print("Areas without a backbone ABR get OSPF virtual links")
    print("=" * 68)

    plan = {
        "routers": [
            {"id": "R1", "container": "r1", "router_id": "1.1.1.1"},
            {"id": "R2", "container": "r2", "router_id": "2.2.2.2"},
            {"id": "R3", "container": "r3", "router_id": "3.3.3.3"},
            {"id": "R4", "container": "r4", "router_id": "4.4.4.4"},
        ],
        "links": [
            {"source": "R1", "target": "R2", "area": 0},
            {"source": "R1", "target": "R3", "area": 1},
            {"source": "R2", "target": "R4", "area": 2},
            {"source": "R3", "target": "R4", "area": 3},
        ],
    }
    expected = {
        "R1": [(1, "3.3.3.3")],
        "R2": [(2, "4.4.4.4")],
        "R3": [(1, "1.1.1.1")],
        "R4": [(2, "2.2.2.2")],
    }
    check(_virtual_links(plan) == expected, "both ends of each virtual link are configured")


def test_convergence_expects_remote_routes() -> None:
    print("\n" + "=" * 68)
    print("Deployment waits for routes beyond each router's own links")
    print("=" * 68)

    plan = {
        "routers": [
            {"id": "R1", "container": "r1"},
            {"id": "R2", "container": "r2"},
            {"id": "R3", "container": "r3"},
        ],
        "links": [
            {"source": "R1", "target": "R2"},
            {"source": "R2", "target": "R3"},
            {"source": "R1", "target": "R3"},
        ],
    }
    expected = _expected_route_counts(plan)
    check(expected == {"r1": 3, "r2": 3, "r3": 3}, "every router must learn every transit subnet")


def test_rows_without_throughput_are_refused() -> None:
    print("\n" + "=" * 68)
    print("A row that could not be measured is not written")
    print("=" * 68)

    before, _ = get_training_data()
    record_measurement({
        "latency_ms": 4.0,
        "packet_loss_percent": 0.0,
        "hop_count": 2,
        "total_cost": 20,
        "congestion_level": 0.1,
    })
    after, _ = get_training_data()
    check(len(after) == len(before), "a measurement with no throughput number added no row")

    record_measurement({
        "latency_ms": 4.0,
        "packet_loss_percent": 0.0,
        "bandwidth_mbps": 120.0,
        "hop_count": 2,
        "total_cost": 20,
        "congestion_level": 0.1,
    })
    final, _ = get_training_data()
    check(len(final) == len(before) + 1, "a fully measured row was written")


def test_evaluations() -> None:
    print("\n" + "=" * 68)
    print("RF and DQN are evaluated separately on held-out measured rows")
    print("=" * 68)

    reset()
    seed_rows("eval")
    rf = ai_route_service.evaluate_random_forest("eval")
    dqn = dqn_service.evaluate_dqn("eval")

    check(rf["available"] and dqn["available"], "both held-out evaluations are available")
    check(rf["model"] != dqn["model"], "the cards name different models")
    check(
        "all collected topologies" in (rf["notes"] or "")
        and "all collected topologies" in (dqn["notes"] or ""),
        "both cards state that their scores are global",
    )
    check(
        isinstance(rf["accuracy_percent"], (int, float))
        and isinstance(dqn["accuracy_percent"], (int, float)),
        f"both cards report an accuracy ({rf.get('accuracy_percent')} vs {dqn.get('accuracy_percent')})",
    )
    check(
        rf["measured_rows"] == dqn["measured_rows"] == 120,
        "both evaluations use the same measured rows",
    )
    check(
        rf["confusion_matrix"] != dqn["confusion_matrix"],
        "the confusion matrices are not copies",
    )


def clean_graph() -> nx.Graph:
    G = nx.Graph()
    for a, b in (("S", "A"), ("A", "D"), ("S", "B"), ("B", "D")):
        G.add_edge(a, b, cost=5 if b == "A" else 10,
                   latency=0.2, bandwidth=1000, loss_probability=0)
    return G


def impaired_graph() -> nx.Graph:
    G = nx.Graph()
    edges = [
        ("S", "A", 10, 0.04, 200, 15),
        ("A", "D", 15, 0.04, 100, 15),
        ("S", "B", 40, 0.006, 20, 2),
        ("B", "C", 40, 0.006, 20, 2),
        ("C", "E", 40, 0.006, 20, 2),
        ("E", "F", 40, 0.006, 20, 2),
        ("F", "D", 40, 0.006, 20, 2),
    ]
    for a, b, latency, loss, bandwidth, cost in edges:
        G.add_edge(a, b, cost=cost, latency=latency,
                   bandwidth=bandwidth, loss_probability=loss)
    return G


def test_paths() -> None:
    print("\n" + "=" * 68)
    print("Agreement is earned, not forced")
    print("=" * 68)

    reset()
    seed_rows("routing")
    G = clean_graph()
    ospf = rank_by_cost(G, "S", "D")["best"]["path"]
    rf = rank_paths(G, "S", "D", "routing")["best"]["path"]
    dqn = rank_paths_dqn(G, "S", "D", "routing")["best"]["path"]
    check(ospf == rf == dqn, f"all methods agree when links are identical ({ospf})")

    G = impaired_graph()
    rf = rank_paths(G, "S", "D", "routing")["best"]["path"]
    dqn = rank_paths_dqn(G, "S", "D", "routing")["best"]["path"]
    check(rf != dqn, f"changed link conditions separate the models ({rf} vs {dqn})")


def main() -> None:
    try:
        test_measured_only()
        test_no_fallback()
        test_topology_scope()
        test_topology_identity()
        test_unknown_metrics_are_absent()
        test_cost_ranking()
        test_discovered_signature_handles_link_dicts()
        test_non_backbone_areas_get_virtual_links()
        test_convergence_expects_remote_routes()
        test_rows_without_throughput_are_refused()
        test_evaluations()
        test_paths()
    finally:
        database.DB_PATH = _ORIGINAL_DB_PATH
        for path in _TEMP_DB_PATHS:
            if os.path.exists(path):
                os.unlink(path)
    print("\n" + "=" * 68)
    if FAILURES:
        print(f"{len(FAILURES)} CHECK(S) FAILED")
        for failure in FAILURES:
            print(f"  - {failure}")
        raise SystemExit(1)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
