"""DQN-style path scorer used as a third routing method."""

from __future__ import annotations

import time
from typing import Any

from sklearn.neural_network import MLPRegressor
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from database import get_training_data

_LABEL_TO_REWARD = {"Low": 1.0, "Medium": 0.5, "High": 0.0}
_REWARD_TO_LABEL = [(0.75, "Low"), (0.35, "Medium"), (-1.0, "High")]

_cache: dict[str, dict[str, Any]] = {}
_eval_cache: dict[str, dict[str, Any]] = {}
_TTL = 60.0


def reset_training_caches() -> None:
    """Clear model and evaluation caches."""
    _cache.clear()
    _eval_cache.clear()


def _reward_for_label(label: str) -> float:
    return _LABEL_TO_REWARD.get(str(label), 0.5)


def _label_for_reward(value: float) -> str:
    for threshold, label in _REWARD_TO_LABEL:
        if value >= threshold:
            return label
    return "High"


def _cache_key(topology_signature: str | None) -> str:
    return topology_signature or "all"


def _fit(
    topology_signature: str | None = None,
) -> tuple[MLPRegressor | None, str]:
    now = time.monotonic()
    key = _cache_key(topology_signature)
    cached = _cache.setdefault(
        key, {"at": 0.0, "model": None, "basis": "no training data"}
    )
    if cached["model"] is not None and now - cached["at"] < _TTL:
        return cached["model"], cached["basis"]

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
        cached.update(at=now, model=None, basis=basis)
        return None, basis

    rewards = [_reward_for_label(label) for label in y]
    model = make_pipeline(StandardScaler(), MLPRegressor(
        hidden_layer_sizes=(32, 16),
        activation="relu",
        solver="adam",
        learning_rate_init=0.001,
        max_iter=500,
        random_state=42,
        early_stopping=True,
        n_iter_no_change=15,
        validation_fraction=0.15,
    ))
    model.fit(X, rewards)
    cached.update(at=now, model=model, basis=basis)
    return model, basis


def score_path(
    features: list[float], topology_signature: str | None = None
) -> tuple[float, str]:
    """Score path."""
    model, basis = _fit(topology_signature)
    if model is None:
        congestion = float(features[5]) if len(features) > 5 else 0.5
        return 1.0 - congestion, basis
    q = float(model.predict([features])[0])
    q = max(0.0, min(1.0, q))
    return q, basis


def evaluate_dqn(topology_signature: str | None = None) -> dict:
    """Evaluate dqn."""
    from sklearn.metrics import accuracy_score, confusion_matrix
    from sklearn.model_selection import train_test_split

    X, y = get_training_data(topology_signature)
    now = time.monotonic()
    key = _cache_key(topology_signature)
    cached = _eval_cache.setdefault(
        key, {"at": 0.0, "rows": -1, "value": None}
    )
    if cached["value"] is not None and cached["rows"] == len(y) and now - cached["at"] < _TTL:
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

    model = make_pipeline(StandardScaler(), MLPRegressor(
        hidden_layer_sizes=(32, 16),
        activation="relu",
        solver="adam",
        learning_rate_init=0.001,
        max_iter=500,
        random_state=42,
        early_stopping=True,
        n_iter_no_change=15,
        validation_fraction=0.15,
    ))
    model.fit(X_train, [_reward_for_label(l) for l in y_train])
    pred_rewards = model.predict(X_test).tolist()
    pred = [_label_for_reward(v) for v in pred_rewards]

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
        "model": "DQN (MLP Q-network)",
        "accuracy": round(accuracy, 4),
        "accuracy_percent": round(accuracy * 100, 2),
        "confusion_matrix": {"labels": present_labels, "matrix": cm.tolist()},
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
