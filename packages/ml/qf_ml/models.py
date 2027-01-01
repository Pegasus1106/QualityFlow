"""Model pipelines, the deterministic fixture scorer, and verified artifact loading."""

from __future__ import annotations

import json
import math
from typing import Any, Protocol

import joblib
import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler

from qf_contracts import FEATURE_ALLOWLIST, NUMERIC_FEATURES

ALGORITHMS = ("logreg", "hgb", "rf")

# Small, bounded search spaces. Selection uses validation PR-AUC only.
SEARCH_SPACE: dict[str, list[dict[str, Any]]] = {
    "logreg": [{"alpha": a} for a in (10.0, 1.0, 0.1)],  # alpha = 1/C (scikit-learn >= 1.10)
    "hgb": [{"max_depth": d, "learning_rate": lr} for d in (3, 6) for lr in (0.05, 0.1)],
    "rf": [{"n_estimators": 200, "max_depth": d, "min_samples_leaf": m} for d in (8, None) for m in (1, 5)],
}


def to_frame(features: list[dict[str, Any]]) -> pd.DataFrame:
    """Build the model input strictly from the allowlist; any other key is rejected."""
    for f in features:
        extra = set(f) - set(FEATURE_ALLOWLIST)
        if extra:
            raise ValueError(f"unexpected feature keys: {sorted(extra)}")
    df = pd.DataFrame(features, columns=list(FEATURE_ALLOWLIST))
    for c in NUMERIC_FEATURES:
        df[c] = df[c].astype(float)
    return df


def build_pipeline(algorithm: str, params: dict[str, Any], seed: int) -> Pipeline:
    pre = ColumnTransformer(
        [
            ("num", StandardScaler(), list(NUMERIC_FEATURES)),
            ("cat", OneHotEncoder(categories=[["L", "M", "H"]], handle_unknown="error"), ["type"]),
        ]
    )
    clf: Any
    if algorithm == "logreg":
        clf = LogisticRegression(max_iter=2000, class_weight="balanced", random_state=seed, **params)
    elif algorithm == "hgb":
        clf = HistGradientBoostingClassifier(random_state=seed, max_iter=300, early_stopping=False, **params)
    elif algorithm == "rf":
        clf = RandomForestClassifier(random_state=seed, n_jobs=1, class_weight="balanced_subsample", **params)
    else:
        raise ValueError(f"unknown algorithm {algorithm}")
    return Pipeline([("pre", pre), ("clf", clf)])


class Scorer(Protocol):
    is_fixture: bool

    def predict_proba(self, features: list[dict[str, Any]]) -> np.ndarray: ...


class SklearnScorer:
    is_fixture = False

    def __init__(self, pipeline: Pipeline):
        self.pipeline = pipeline

    def predict_proba(self, features: list[dict[str, Any]]) -> np.ndarray:
        proba: np.ndarray = self.pipeline.predict_proba(to_frame(features))[:, 1]
        return proba


class FixtureScorer:
    """Deterministic hand-set logistic scorer for UI/API development.

    Clearly marked ``is_fixture``; its outputs are never presented as a trained model's.
    """

    is_fixture = True

    def __init__(self, spec: dict[str, Any]):
        if spec.get("kind") != "fixture-logistic/v1":
            raise ValueError("not a fixture spec")
        self.spec = spec

    def predict_proba(self, features: list[dict[str, Any]]) -> np.ndarray:
        s = self.spec
        out = []
        for f in to_frame(features).to_dict("records"):
            z = s["intercept"] + s["type_offset"].get(f["type"], 0.0)
            for k, (center, weight) in s["terms"].items():
                z += weight * (float(f[k]) - center)
            out.append(1.0 / (1.0 + math.exp(-z)))
        return np.array(out)


FIXTURE_SPEC: dict[str, Any] = {
    "kind": "fixture-logistic/v1",
    "note": "Deterministic development fixture. Not trained. Not evidence of model quality.",
    "intercept": -4.0,
    "type_offset": {"L": 0.3, "M": 0.0, "H": -0.3},
    "terms": {
        "torque_nm": [40.0, 0.09],
        "tool_wear_min": [110.0, 0.012],
        "rotational_speed_rpm": [1540.0, -0.002],
        "process_temperature_k": [310.0, 0.05],
        "air_temperature_k": [300.0, 0.05],
    },
}


def write_fixture(path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(FIXTURE_SPEC, fh, sort_keys=True, indent=2)


def load_scorer(verified_path: str, algorithm: str) -> Scorer:
    """Load an artifact whose digest the caller already verified against the database."""
    if algorithm == "fixture":
        with open(verified_path, encoding="utf-8") as fh:
            return FixtureScorer(json.load(fh))
    pipeline = joblib.load(verified_path)  # trusted build output only (see artifacts module docstring)
    if not isinstance(pipeline, Pipeline):
        raise TypeError("artifact is not a scikit-learn Pipeline")
    return SklearnScorer(pipeline)
