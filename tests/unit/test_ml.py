from __future__ import annotations

import numpy as np
import pytest
from tests.fixtures import synthetic_ai4i_csv

from qf_contracts import FEATURE_ALLOWLIST
from qf_ml.data import EXCLUDED_COLUMNS, TARGET_COLUMN, blocked_split, parse_ai4i_csv, split_counts
from qf_ml.evaluate import GATES, evaluate_gates, select_threshold
from qf_ml.models import FIXTURE_SPEC, FixtureScorer, build_pipeline, to_frame
from qf_ml.train import train_and_evaluate


def test_feature_allowlist_excludes_targets_and_identifiers() -> None:
    assert TARGET_COLUMN not in FEATURE_ALLOWLIST
    for col in EXCLUDED_COLUMNS:
        assert col not in FEATURE_ALLOWLIST
    assert not {"twf", "hdf", "pwf", "osf", "rnf", "machine_failure", "udi", "product_id"} & set(FEATURE_ALLOWLIST)


def test_to_frame_rejects_unknown_keys() -> None:
    f = {
        "type": "M",
        "air_temperature_k": 298,
        "process_temperature_k": 308,
        "rotational_speed_rpm": 1500,
        "torque_nm": 40,
        "tool_wear_min": 10,
        "machine_failure": 1,
    }
    with pytest.raises(ValueError, match="unexpected"):
        to_frame([f])


def test_blocked_split_is_disjoint_and_ordered() -> None:
    b = blocked_split(10000)
    assert b == {"train": (0, 6000), "validation": (6000, 8000), "test": (8000, 10000)}
    sets = [set(range(*v)) for v in b.values()]
    assert not (sets[0] & sets[1]) and not (sets[1] & sets[2]) and not (sets[0] & sets[2])
    assert sum(len(s) for s in sets) == 10000


def test_split_counts() -> None:
    labels = [0] * 90 + [1] * 10
    c = split_counts(labels, blocked_split(100))
    assert c["test"] == {"rows": 20, "positive": 10, "negative": 10}


def test_parser_rejects_unknown_and_missing_columns() -> None:
    bad = b"Type,Air temperature [K],Secret\nM,300,1\n"
    res = parse_ai4i_csv(bad)
    assert not res.ok
    msgs = {e["column"] for e in res.errors}
    assert "Secret" in msgs and "Torque [Nm]" in msgs


def test_parser_reports_row_errors_actionably() -> None:
    raw = synthetic_ai4i_csv(20, seed=1).replace(b",42.", b",abc", 1)
    res = parse_ai4i_csv(raw)
    if res.error_count == 0:  # the replaced token may not exist for this seed
        raw = synthetic_ai4i_csv(20, seed=1) + b"21,X1,Q,300,310,1500,40,10,0,0,0,0,0,0\n"
        res = parse_ai4i_csv(raw)
    assert not res.ok and res.errors[0]["row"] is not None


def test_parser_accepts_synthetic_fixture() -> None:
    res = parse_ai4i_csv(synthetic_ai4i_csv(200, seed=3))
    assert res.ok and len(res.features) == 200 and set(res.features[0]) == set(FEATURE_ALLOWLIST)


def test_preprocessing_fits_on_train_only(tmp_path) -> None:  # type: ignore[no-untyped-def]
    res = parse_ai4i_csv(synthetic_ai4i_csv(1000, seed=5, positive_rate=0.1))
    tr = train_and_evaluate(
        res.features,
        res.labels,
        algorithm="logreg",
        seed=7,
        dataset_sha256="0" * 64,
        out_dir=str(tmp_path),
        max_candidates=1,
    )
    import joblib

    pipe = joblib.load(tr.artifact_path)
    scaler = pipe.named_steps["pre"].named_transformers_["num"]
    train_torque = np.array([f["torque_nm"] for f in res.features[:600]])
    all_torque = np.array([f["torque_nm"] for f in res.features])
    idx = list(pipe.named_steps["pre"].transformers_[0][2]).index("torque_nm")
    assert scaler.mean_[idx] == pytest.approx(train_torque.mean())
    assert scaler.mean_[idx] != pytest.approx(all_torque.mean())


def test_training_is_reproducible(tmp_path) -> None:  # type: ignore[no-untyped-def]
    res = parse_ai4i_csv(synthetic_ai4i_csv(1000, seed=11, positive_rate=0.08))
    a = train_and_evaluate(
        res.features,
        res.labels,
        algorithm="hgb",
        seed=3,
        dataset_sha256="1" * 64,
        out_dir=str(tmp_path / "a"),
        max_candidates=2,
    )
    b = train_and_evaluate(
        res.features,
        res.labels,
        algorithm="hgb",
        seed=3,
        dataset_sha256="1" * 64,
        out_dir=str(tmp_path / "b"),
        max_candidates=2,
    )
    for k in ("pr_auc", "roc_auc", "recall", "precision", "brier"):
        assert a.validation_report[k] == pytest.approx(b.validation_report[k], abs=1e-9)
    assert a.threshold == pytest.approx(b.threshold)
    assert a.split_manifest["sha256"] == b.split_manifest["sha256"]


def test_low_sample_comparison_is_inconclusive() -> None:
    small = {"counts": {"positive": 5, "negative": 300, "rows": 305}, "pr_auc": 0.9, "recall": 1.0}
    base = {"counts": {"positive": 5, "negative": 300, "rows": 305}, "pr_auc": 0.5, "recall": 0.2}
    verdict, gates = evaluate_gates(small, base, True, True)
    assert verdict == "inconclusive"
    assert {g["gate"]: g["status"] for g in gates}["pr_auc_vs_baseline"] == "inconclusive"


def test_gates_fail_when_candidate_drops() -> None:
    c = {"counts": {"positive": 45, "negative": 1955, "rows": 2000}, "pr_auc": 0.60, "recall": 0.70}
    b = {"counts": {"positive": 45, "negative": 1955, "rows": 2000}, "pr_auc": 0.70, "recall": 0.80}
    verdict, _ = evaluate_gates(c, b, True, True)
    assert verdict == "fail"
    c2 = {**c, "pr_auc": 0.69, "recall": 0.76}
    assert evaluate_gates(c2, b, True, True)[0] == "pass"
    assert GATES["pr_auc_max_drop"] == 0.02  # gates are reviewed constants, not tuned to make a demo pass


def test_threshold_selection_in_unit_interval() -> None:
    y = np.array([0, 0, 1, 1, 0, 1])
    p = np.array([0.1, 0.2, 0.8, 0.7, 0.3, 0.9])
    t = select_threshold(y, p)
    assert 0 < t < 1 and ((p >= t).astype(int) == y).all()


def test_fixture_scorer_is_deterministic_and_marked() -> None:
    s = FixtureScorer(FIXTURE_SPEC)
    f = {
        "type": "L",
        "air_temperature_k": 300,
        "process_temperature_k": 310,
        "rotational_speed_rpm": 1400,
        "torque_nm": 60,
        "tool_wear_min": 200,
    }
    assert s.is_fixture
    assert s.predict_proba([f])[0] == s.predict_proba([f])[0]
    assert 0 < s.predict_proba([f])[0] < 1


def test_pipeline_rejects_unknown_category() -> None:
    res = parse_ai4i_csv(synthetic_ai4i_csv(200, seed=2, positive_rate=0.2))
    pipe = build_pipeline("logreg", {"alpha": 1.0}, 0).fit(to_frame(res.features), res.labels)
    bad = dict(res.features[0], type="Z")
    with pytest.raises(ValueError):
        pipe.predict_proba(to_frame([bad]))
