"""Evaluation report and provisional promotion gates (doc 03 §3)."""

from __future__ import annotations

from typing import Any

import numpy as np
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    confusion_matrix,
    f1_score,
    precision_recall_curve,
    precision_score,
    recall_score,
    roc_auc_score,
)

GATES = {
    "pr_auc_max_drop": 0.02,
    "recall_max_drop": 0.05,
    "min_positive": 30,
    "min_negative": 100,
}
BOOTSTRAP_RESAMPLES = 400
BOOTSTRAP_BLOCK = 50
SEGMENT_MIN_POSITIVE = 10

LIMITATIONS = [
    "AI4I 2020 is a synthetic dataset; labels come from a generation process, not field failures.",
    "Rows are not longitudinal device histories; simulated device IDs do not create independent units.",
    "The split is a blocked source-order split, not a chronological field validation.",
    "Confidence intervals use a moving-block bootstrap over source order (block=50 rows); rows may still be "
    "dependent in ways the block size does not capture.",
    "Positive class is rare; small positive counts make recall and precision estimates unstable.",
]


def select_threshold(y: np.ndarray, p: np.ndarray) -> float:
    """Maximize F1 on validation; ties broken toward the higher threshold."""
    prec, rec, thr = precision_recall_curve(y, p)
    f1 = np.where(prec[:-1] + rec[:-1] > 0, 2 * prec[:-1] * rec[:-1] / np.maximum(prec[:-1] + rec[:-1], 1e-12), 0)
    best = float(np.max(f1))
    idx = int(np.flatnonzero(f1 == best)[-1])
    t = float(thr[idx])
    return min(max(t, 1e-6), 1 - 1e-6)


def _safe_auc(fn: Any, y: np.ndarray, p: np.ndarray) -> float | None:
    if len(np.unique(y)) < 2:
        return None
    return float(fn(y, p))


def _block_bootstrap(y: np.ndarray, p: np.ndarray, threshold: float, seed: int) -> dict[str, list[float] | None]:
    rng = np.random.default_rng(seed)
    n = len(y)
    nblocks = max(1, int(np.ceil(n / BOOTSTRAP_BLOCK)))
    stats: dict[str, list[float]] = {"pr_auc": [], "roc_auc": [], "recall": [], "precision": []}
    for _ in range(BOOTSTRAP_RESAMPLES):
        starts = rng.integers(0, max(1, n - BOOTSTRAP_BLOCK + 1), size=nblocks)
        idx = np.concatenate([np.arange(int(s), min(int(s) + BOOTSTRAP_BLOCK, n)) for s in starts])[:n]
        yb, pb = y[idx], p[idx]
        if len(np.unique(yb)) < 2:
            continue
        pred = (pb >= threshold).astype(int)
        stats["pr_auc"].append(average_precision_score(yb, pb))
        stats["roc_auc"].append(roc_auc_score(yb, pb))
        stats["recall"].append(recall_score(yb, pred, zero_division=0))
        stats["precision"].append(precision_score(yb, pred, zero_division=0))
    out: dict[str, list[float] | None] = {}
    for k, v in stats.items():
        out[k] = [float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))] if len(v) >= 50 else None
    return out


def _calibration(y: np.ndarray, p: np.ndarray, bins: int = 10) -> list[dict[str, float | int]]:
    edges = np.linspace(0, 1, bins + 1)
    out = []
    for i in range(bins):
        m = (p >= edges[i]) & ((p < edges[i + 1]) if i < bins - 1 else (p <= edges[i + 1]))
        if m.sum() == 0:
            continue
        out.append(
            {
                "bin_low": float(edges[i]),
                "bin_high": float(edges[i + 1]),
                "count": int(m.sum()),
                "mean_predicted": float(p[m].mean()),
                "observed_rate": float(y[m].mean()),
            }
        )
    return out


def decision_metrics(y: np.ndarray, p: np.ndarray, threshold: float) -> dict[str, Any]:
    pred = (p >= threshold).astype(int)
    tn, fp, fn, tp = confusion_matrix(y, pred, labels=[0, 1]).ravel()
    return {
        "precision": float(precision_score(y, pred, zero_division=0)),
        "recall": float(recall_score(y, pred, zero_division=0)),
        "f1": float(f1_score(y, pred, zero_division=0)),
        "confusion": {"tn": int(tn), "fp": int(fp), "fn": int(fn), "tp": int(tp)},
    }


def split_report(y: np.ndarray, p: np.ndarray, threshold: float, types: list[str], seed: int) -> dict[str, Any]:
    pos = int(y.sum())
    rep: dict[str, Any] = {
        "counts": {"rows": len(y), "positive": pos, "negative": len(y) - pos},
        "pr_auc": _safe_auc(average_precision_score, y, p),
        "roc_auc": _safe_auc(roc_auc_score, y, p),
        "brier": float(brier_score_loss(y, p)) if len(y) else None,
        "threshold": threshold,
        **decision_metrics(y, p, threshold),
        "ci95": _block_bootstrap(y, p, threshold, seed),
        "calibration": _calibration(y, p),
    }
    segs = []
    tarr = np.array(types)
    for t in ("L", "M", "H"):
        m = tarr == t
        ys, ps = y[m], p[m]
        spos = int(ys.sum())
        seg = {
            "segment": f"type={t}",
            "rows": int(m.sum()),
            "positive": spos,
            "pr_auc": _safe_auc(average_precision_score, ys, ps) if m.sum() else None,
            **(decision_metrics(ys, ps, threshold) if m.sum() else {}),
            "warning": None,
        }
        if spos < SEGMENT_MIN_POSITIVE:
            seg["warning"] = f"only {spos} positive examples; segment metrics are not reliable"
        segs.append(seg)
    rep["segments"] = segs
    return rep


def evaluate_gates(
    candidate: dict[str, Any], baseline: dict[str, Any] | None, contract_ok: bool, traceability_ok: bool
) -> tuple[str, list[dict[str, Any]]]:
    """Return (verdict, gate list). Verdict is pass, fail, or inconclusive. Thresholds are never lowered here."""
    gates: list[dict[str, Any]] = []
    counts = candidate["counts"]
    sufficient = counts["positive"] >= GATES["min_positive"] and counts["negative"] >= GATES["min_negative"]
    gates.append(
        {
            "gate": "sample_sufficiency",
            "status": "pass" if sufficient else "inconclusive",
            "detail": f"{counts['positive']} positive / {counts['negative']} negative labeled examples; "
            f"requires >= {GATES['min_positive']} / {GATES['min_negative']}",
        }
    )
    gates.append(
        {
            "gate": "contract",
            "status": "pass" if contract_ok else "fail",
            "detail": "feature schema and artifact digest verified" if contract_ok else "verification failed",
        }
    )
    gates.append(
        {
            "gate": "traceability",
            "status": "pass" if traceability_ok else "fail",
            "detail": "dataset hash, split manifest, code version, seed, artifact digest recorded"
            if traceability_ok
            else "a required reference (code version or split manifest) is missing",
        }
    )
    if baseline is None or not sufficient:
        why = "no trained baseline to compare" if baseline is None else "insufficient samples for a comparative verdict"
        gates.append({"gate": "pr_auc_vs_baseline", "status": "inconclusive", "detail": why})
        gates.append({"gate": "recall_vs_baseline", "status": "inconclusive", "detail": why})
    else:
        c_pr, b_pr = candidate.get("pr_auc"), baseline.get("pr_auc")
        if c_pr is None or b_pr is None:
            gates.append({"gate": "pr_auc_vs_baseline", "status": "inconclusive", "detail": "PR-AUC undefined"})
        else:
            ok = c_pr >= b_pr - GATES["pr_auc_max_drop"]
            gates.append(
                {
                    "gate": "pr_auc_vs_baseline",
                    "status": "pass" if ok else "fail",
                    "detail": f"candidate {c_pr:.3f} vs baseline {b_pr:.3f}; allowed drop {GATES['pr_auc_max_drop']}",
                }
            )
        ok = candidate["recall"] >= baseline["recall"] - GATES["recall_max_drop"]
        gates.append(
            {
                "gate": "recall_vs_baseline",
                "status": "pass" if ok else "fail",
                "detail": f"candidate {candidate['recall']:.3f} vs baseline {baseline['recall']:.3f}; "
                f"allowed drop {GATES['recall_max_drop']}",
            }
        )
    statuses = {g["status"] for g in gates}
    verdict = "fail" if "fail" in statuses else ("inconclusive" if "inconclusive" in statuses else "pass")
    return verdict, gates
