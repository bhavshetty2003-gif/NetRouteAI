"""SQLite persistence for training data and measured observations."""

import os
import sqlite3
from datetime import datetime

DB_PATH = os.path.join(os.path.dirname(__file__), "training_data.db")

LABELS = ("Low", "Medium", "High")

MIN_TRAINING_ROWS = 100


def get_db():
    """Get db."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Init db."""
    conn = get_db()
    cursor = conn.cursor()

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS network_metrics (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL,
            latency_ms REAL NOT NULL,
            packet_loss_percent REAL NOT NULL,
            bandwidth_mbps REAL NOT NULL,
            hop_count INTEGER NOT NULL,
            link_cost INTEGER NOT NULL,
            congestion_level REAL NOT NULL,
            label TEXT NOT NULL,
            topology_id TEXT,
            topology_type TEXT,
            topology_signature TEXT,
            origin TEXT NOT NULL DEFAULT 'measured'
        )
    """)

    existing = {r["name"] for r in cursor.execute("PRAGMA table_info(network_metrics)")}
    for column, ddl in (
        ("origin", "ALTER TABLE network_metrics ADD COLUMN origin TEXT NOT NULL DEFAULT 'measured'"),
        ("topology_type", "ALTER TABLE network_metrics ADD COLUMN topology_type TEXT"),
        ("topology_id", "ALTER TABLE network_metrics ADD COLUMN topology_id TEXT"),
        ("profile", "ALTER TABLE network_metrics ADD COLUMN profile TEXT"),
        ("topology_signature", "ALTER TABLE network_metrics ADD COLUMN topology_signature TEXT"),
    ):
        if column not in existing:
            cursor.execute(ddl)

    cursor.execute("DROP TABLE IF EXISTS training_samples")
    cursor.execute("DELETE FROM network_metrics WHERE origin = 'synthetic'")

    conn.commit()
    conn.close()


def classify(latency_ms: float, packet_loss: float, congestion: float) -> str:
    """Classify."""
    if packet_loss > 5 or latency_ms > 100:
        return "High"
    if packet_loss > 2 or latency_ms > 50 or congestion > 0.7:
        return "Medium"
    return "Low"


def get_training_data(
    topology_signature: str | None = None,
) -> tuple[list[list[float]], list[str]]:
    """Get measured training data, optionally scoped to one topology."""
    conn = get_db()
    if topology_signature is None:
        rows = conn.execute("""
            SELECT latency_ms, packet_loss_percent, bandwidth_mbps, hop_count,
                   link_cost, congestion_level, label
            FROM network_metrics
            WHERE origin = 'measured'
        """).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT latency_ms, packet_loss_percent, bandwidth_mbps, hop_count,
                   link_cost, congestion_level, label
            FROM network_metrics
            WHERE origin = 'measured' AND topology_signature = ?
            """,
            (topology_signature,),
        ).fetchall()
    conn.close()

    return [list(r[:6]) for r in rows], [r[6] for r in rows]


def insert_network_metrics(
    latency, packet_loss, bandwidth, hop_count, link_cost, congestion, label,
    topology_id=None, topology_type=None, profile=None, topology_signature=None,
):
    """Insert measured network metrics."""
    conn = get_db()
    conn.execute("""
        INSERT INTO network_metrics
        (timestamp, latency_ms, packet_loss_percent, bandwidth_mbps, hop_count,
         link_cost, congestion_level, label, topology_id, topology_type, origin,
         profile, topology_signature)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'measured', ?, ?)
    """, (
        datetime.now().isoformat(),
        latency, packet_loss, bandwidth, hop_count, link_cost, congestion, label,
        topology_id, topology_type, profile, topology_signature,
    ))
    conn.commit()
    conn.close()


def record_measurement(measurement: dict, topology_type: str = "lab", profile: str | None = None) -> None:
    """Record measurement."""
    bandwidth = measurement.get("bandwidth_mbps")
    if bandwidth is None:
        return
    insert_network_metrics(
        latency=measurement["latency_ms"],
        packet_loss=measurement["packet_loss_percent"],
        bandwidth=bandwidth,
        hop_count=measurement.get("hop_count") or 1,
        link_cost=int(measurement.get("total_cost", 1)),
        congestion=measurement.get("congestion_level", 0.0),
        label=classify(
            measurement["latency_ms"],
            measurement["packet_loss_percent"],
            measurement.get("congestion_level", 0.0),
        ),
        topology_id=measurement.get("topology_id"),
        topology_type=topology_type,
        profile=profile or measurement.get("profile"),
        topology_signature=measurement.get("topology_signature"),
    )


def dataset_stats() -> dict:
    """Dataset stats."""
    conn = get_db()
    row = conn.execute("""
        SELECT
            COUNT(*) AS total,
            SUM(CASE WHEN origin = 'measured' THEN 1 ELSE 0 END) AS measured,
            SUM(CASE WHEN origin = 'synthetic' THEN 1 ELSE 0 END) AS synthetic
        FROM network_metrics
    """).fetchone()
    labels = conn.execute(
        "SELECT label, COUNT(*) AS n FROM network_metrics GROUP BY label"
    ).fetchall()
    measured_labels = conn.execute(
        "SELECT DISTINCT label FROM network_metrics WHERE origin = 'measured'"
    ).fetchall()
    topology_counts = conn.execute("""
        SELECT COUNT(DISTINCT topology_signature) AS known,
               SUM(CASE WHEN topology_signature IS NULL THEN 1 ELSE 0 END) AS unscoped
        FROM network_metrics
        WHERE origin = 'measured'
    """).fetchone()
    conn.close()

    total = row["total"] or 0
    measured = row["measured"] or 0

    class_count = len({r["label"] for r in measured_labels})
    ready = measured >= MIN_TRAINING_ROWS and class_count >= 2
    if ready:
        reason = f"{measured} measured rows across {class_count} classes"
    elif measured < MIN_TRAINING_ROWS:
        reason = (
            f"{measured} measured rows; {MIN_TRAINING_ROWS} are needed for a "
            f"model that decides real forwarding"
        )
    else:
        reason = (
            f"the measured rows cover {class_count} class(es); at least 2 are "
            f"needed so the model can tell them apart"
        )

    return {
        "total": total,
        "measured": measured,
        "synthetic": row["synthetic"] or 0,
        "measured_ratio": measured / total if total else 0.0,
        "labels": {r["label"]: r["n"] for r in labels},
        "ready_for_training": ready,
        "ready_reason": reason,
        "min_training_rows": MIN_TRAINING_ROWS,
        "topologies": topology_counts["known"] or 0,
        "unscoped_measured": topology_counts["unscoped"] or 0,
    }
