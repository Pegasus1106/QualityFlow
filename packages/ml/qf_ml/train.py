"""Reproducible training contract (doc 03 §2). Pure functions: no database or network access."""

from __future__ import annotations

import os
import platform
import subprocess
import time
from dataclasses import dataclass
from typing import Any

import joblib
import numpy as np
import sklearn
from sklearn.metrics import average_precision_score

from qf_contracts import FEATURE_ALLOWLIST
from qf_core.canonical import content_digest, file_sha256

from .data import SPLIT_PROTOCOL, blocked_split, split_counts, training_ranges
from .evaluate import GATES, LIMITATIONS, select_threshold, split_report
from .models import ALGORITHMS, SEARCH_SPACE, build_pipeline, load_scorer, to_frame


@dataclass
class TrainResult:
    algorithm: str
    params: dict[str, Any]
    threshold: float
    artifact_path: str
    artifact_sha256: str
    validation_report: dict[str, Any]
    split_manifest: dict[str, Any]
    search: list[dict[str, Any]]
    provenance: dict[str, Any]


def environment_fingerprint() -> dict[str, str]:
    env = {
        "python": platform.python_version(),
        "sklearn": sklearn.__version__,
        "numpy": np.__version__,
        "joblib": joblib.__version__,
    }
    try:
        import pandas as pd

        env["pandas"] = pd.__version__
    except ImportError:  # pragma: no cover
        pass
    env["hash"] = content_digest(env)
    return env


def source_tree_hash() -> str:
    """SHA-256 over the Python sources and lock file: a precise code reference when no git commit exists."""
    import hashlib
    from pathlib import Path

    root = Path(__file__).resolve().parents[3]
    h = hashlib.sha256()
    files = sorted(
        p
        for d in ("packages", "services", "db/migrations")
        for p in (root / d).rglob("*.py")
        if "__pycache__" not in p.parts
    )
    lock = root / "requirements" / "lock.txt"
    for p in [*files, lock] if lock.exists() else files:
        h.update(str(p.relative_to(root)).encode())
        h.update(p.read_bytes())
    return f"tree-sha256:{h.hexdigest()[:16]}"


def code_version() -> str:
    """Git commit (CI/images pass QF_CODE_VERSION), else the working tree's source hash. Never a bare 'dev'."""
    v = os.environ.get("QF_CODE_VERSION", "").strip()
    if v and v != "dev":
        return v
    try:
        # Development fallback only; release images always set QF_CODE_VERSION.
        cmd = ["git", "rev-parse", "--short=12", "HEAD"]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)  # noqa: S603
        if out.returncode == 0 and out.stdout.strip():
            return f"git:{out.stdout.strip()}"
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        return source_tree_hash()
    except OSError:
        return "unknown"


def build_split_manifest(dataset_sha256: str, labels: list[int]) -> dict[str, Any]:
    n = len(labels)
    b = blocked_split(n)
    manifest = {
        "protocol": SPLIT_PROTOCOL,
        "dataset_sha256": dataset_sha256,
        "rows": n,
        "boundaries": {k: list(v) for k, v in b.items()},
        "counts": split_counts(labels, b),
        "feature_allowlist": list(FEATURE_ALLOWLIST),
        "fit_scope": "encoders/scalers fit on train only; params and threshold selected on validation only",
        "test_policy": "locked; evaluated once per model version via a final_evaluate job",
    }
    manifest["sha256"] = content_digest(manifest)
    return manifest


def train_and_evaluate(
    features: list[dict[str, Any]],
    labels: list[int],
    *,
    algorithm: str,
    seed: int,
    dataset_sha256: str,
    out_dir: str,
    max_candidates: int = 4,
) -> TrainResult:
    if algorithm not in ALGORITHMS:
        raise ValueError(f"algorithm must be one of {ALGORITHMS}")
    if len(features) != len(labels):
        raise ValueError("features and labels length mismatch")
    manifest = build_split_manifest(dataset_sha256, labels)
    (tr0, tr1), (va0, va1) = manifest["boundaries"]["train"], manifest["boundaries"]["validation"]
    if not (tr1 <= va0):
        raise AssertionError("train and validation overlap")
    x_tr, y_tr = to_frame(features[tr0:tr1]), np.array(labels[tr0:tr1])
    x_va, y_va = to_frame(features[va0:va1]), np.array(labels[va0:va1])
    if len(np.unique(y_tr)) < 2:
        raise ValueError("training split contains a single class; cannot fit a classifier")

    search = []
    best: tuple[float, dict[str, Any], Any] | None = None
    t0 = time.perf_counter()
    for params in SEARCH_SPACE[algorithm][:max_candidates]:
        pipe = build_pipeline(algorithm, params, seed)
        pipe.fit(x_tr, y_tr)
        p_va = pipe.predict_proba(x_va)[:, 1]
        score = float(average_precision_score(y_va, p_va)) if len(np.unique(y_va)) > 1 else float("nan")
        search.append({"params": params, "validation_pr_auc": score})
        if best is None or (score == score and score > best[0]):
            best = (score, params, pipe)
    assert best is not None
    fit_s = time.perf_counter() - t0
    _, params, pipe = best
    p_va = pipe.predict_proba(x_va)[:, 1]
    threshold = select_threshold(y_va, p_va) if len(np.unique(y_va)) > 1 else 0.5

    os.makedirs(out_dir, exist_ok=True)
    path = os.path.join(out_dir, "model.joblib")
    joblib.dump(pipe, path)
    sha = file_sha256(path)

    # Serving measurements on this worker host (cold load + warm batch + single-row latency).
    t1 = time.perf_counter()
    scorer = load_scorer(path, algorithm)
    cold_load_ms = (time.perf_counter() - t1) * 1000
    rows = features[va0:va1]
    t2 = time.perf_counter()
    scorer.predict_proba(rows)
    batch_ms = (time.perf_counter() - t2) * 1000
    single = []
    for r in rows[:50]:
        t3 = time.perf_counter()
        scorer.predict_proba([r])
        single.append((time.perf_counter() - t3) * 1000)

    report = split_report(y_va, p_va, threshold, [f["type"] for f in features[va0:va1]], seed)
    report["split"] = "validation"
    report["serving"] = {
        "cold_load_ms": round(cold_load_ms, 2),
        "batch_rows": len(rows),
        "batch_ms": round(batch_ms, 2),
        "single_row_p50_ms": round(float(np.percentile(single, 50)), 3),
        "single_row_p95_ms": round(float(np.percentile(single, 95)), 3),
        "host": platform.node() or "unknown",
        "note": "Measured once on the worker host during training; not a load-test result.",
    }
    report["limitations"] = LIMITATIONS
    report["gate_settings"] = GATES
    report["training_ranges"] = training_ranges(features[tr0:tr1])
    provenance = {
        "dataset_sha256": dataset_sha256,
        "split_manifest_sha256": manifest["sha256"],
        "code_version": code_version(),
        "environment": environment_fingerprint(),
        "seed": seed,
        "algorithm": algorithm,
        "params": params,
        "search_space_size": len(search),
        "fit_seconds": round(fit_s, 3),
        "artifact_sha256": sha,
    }
    return TrainResult(algorithm, params, threshold, path, sha, report, manifest, search, provenance)


def evaluate_locked_test(
    verified_path: str, algorithm: str, features: list[dict[str, Any]], labels: list[int], threshold: float, seed: int
) -> dict[str, Any]:
    b = blocked_split(len(labels))
    lo, hi = b["test"]
    scorer = load_scorer(verified_path, algorithm)
    p = scorer.predict_proba(features[lo:hi])
    rep = split_report(np.array(labels[lo:hi]), p, threshold, [f["type"] for f in features[lo:hi]], seed)
    rep["split"] = "test"
    rep["limitations"] = LIMITATIONS
    return rep
