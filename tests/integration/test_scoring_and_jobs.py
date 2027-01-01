"""Invariants 3, 4 (fixed routing, idempotent stored effects), envelope quarantine, lease fencing."""

from __future__ import annotations

import time
from typing import Any

import pytest
from sqlalchemy import text

from conftest import drain_direct, login, make_event, run_jobs
from qf_core.db import all_rows, one, scalar, system_tx, tenant_tx

pytestmark = pytest.mark.db


def _outbox_envelope(worker_eng: Any, tenant_id: Any) -> dict[str, Any]:
    with tenant_tx(worker_eng, tenant_id) as c:
        row = one(c, "SELECT payload FROM outbox ORDER BY created_at DESC LIMIT 1")
    assert row is not None
    return row["payload"]


def test_redelivery_converges_to_one_prediction(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    from qf_worker.scoring import process_envelope

    tid = world["tenants"]["plant-a"]["id"]
    client.post("/api/v1/events", json=make_event(), headers=login(client, "a_engineer"))
    env = _outbox_envelope(worker_eng, tid)
    outcomes = [process_envelope(worker_eng, env, worker="t").status for _ in range(3)]
    assert outcomes == ["scored", "duplicate", "duplicate"]
    with tenant_tx(worker_eng, tid) as c:
        assert scalar(c, "SELECT count(*) FROM predictions") == 1


def test_relay_republish_after_crash_is_idempotent(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    """F03 analogue in direct mode: the outbox row is processed, never marked, and processed again."""
    from qf_worker.relay import run_direct_once

    tid = world["tenants"]["plant-a"]["id"]
    client.post("/api/v1/events", json=make_event(), headers=login(client, "a_engineer"))
    env = _outbox_envelope(worker_eng, tid)
    from qf_worker.scoring import process_envelope

    process_envelope(worker_eng, env, worker="crashed-relay")  # effects committed, outbox never marked
    assert run_direct_once(worker_eng, "relay-2") == 1
    with tenant_tx(worker_eng, tid) as c:
        assert scalar(c, "SELECT count(*) FROM predictions") == 1
        assert scalar(c, "SELECT count(*) FROM outbox WHERE published_at IS NULL") == 0


def test_tampered_envelope_is_quarantined_not_scored(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    from qf_worker.scoring import process_envelope

    a, b = world["tenants"]["plant-a"]["id"], world["tenants"]["plant-b"]["id"]
    client.post("/api/v1/events", json=make_event(), headers=login(client, "a_engineer"))
    env = _outbox_envelope(worker_eng, a)
    out = process_envelope(worker_eng, {**env, "tenant_id": str(b)}, worker="t")
    assert out.status == "quarantined" and out.failure_type == "ENVELOPE_MISMATCH"
    out = process_envelope(worker_eng, {**env, "payload_hash": "0" * 64}, worker="t")
    assert out.status == "quarantined"
    out = process_envelope(worker_eng, {**env, "policy_generation": 99}, worker="t")
    assert out.status == "quarantined"
    out = process_envelope(worker_eng, {"garbage": True}, worker="t")
    assert out.status == "quarantined" and out.failure_type == "SCHEMA_INVALID"
    for t in (a, b):
        with tenant_tx(worker_eng, t) as c:
            assert scalar(c, "SELECT count(*) FROM predictions") == 0


def test_demo_fault_errors_fail_visibly_and_dead_letter(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    tid = world["tenants"]["plant-a"]["id"]
    ha = login(client, "a_admin")
    mid = world["tenants"]["plant-a"]["fixture_model_id"]
    assert (
        client.post("/api/v1/demo/faults", json={"model_version_id": mid, "error_rate": 1.0}, headers=ha).status_code
        == 201
    )
    ev = make_event()
    client.post("/api/v1/events", json=ev, headers=ha)
    drain_direct(worker_eng)
    rec = client.get(f"/api/v1/receipts/{ev['event_id']}", headers=ha).json()
    assert rec["status"] == "intervention_required" and "DEMO_FAULT" in rec["last_error"]
    with system_tx(worker_eng) as c:
        assert scalar(c, "SELECT count(*) FROM dlq_records WHERE failure_type = 'DEMO_FAULT'") == 1
    with tenant_tx(worker_eng, tid) as c:
        assert scalar(c, "SELECT count(*) FROM scoring_errors WHERE fault_injected") == 3


def test_viewer_cannot_inject_faults(client: Any, world: dict[str, Any]) -> None:
    mid = world["tenants"]["plant-a"]["fixture_model_id"]
    r = client.post(
        "/api/v1/demo/faults", json={"model_version_id": mid, "error_rate": 1.0}, headers=login(client, "a_engineer")
    )
    assert r.status_code == 403


def test_missing_artifact_fails_without_silent_success(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    from qf_worker.scoring import clear_cache

    tid = world["tenants"]["plant-a"]["id"]
    with tenant_tx(worker_eng, tid) as c:
        c.execute(text("UPDATE model_versions SET artifact_sha256 = :h"), {"h": "f" * 64})
    clear_cache()
    ev = make_event()
    h = login(client, "a_engineer")
    client.post("/api/v1/events", json=ev, headers=h)
    drain_direct(worker_eng)
    rec = client.get(f"/api/v1/receipts/{ev['event_id']}", headers=h).json()
    assert rec["status"] == "intervention_required" and "MODEL_UNAVAILABLE" in rec["last_error"]


# ----------------------------------------------------------------- job leases


def _enqueue(worker_eng: Any, tid: Any, kind: str = "backfill", payload: dict[str, Any] | None = None) -> Any:
    from qf_core.jobs import enqueue

    with tenant_tx(worker_eng, tid) as c:
        return enqueue(c, tenant_id=tid, kind=kind, payload=payload or {}, created_by=None)


def test_lease_fencing_race(world: dict[str, Any], worker_eng: Any) -> None:
    """Worker A stalls, its lease expires, B acquires a newer generation; A cannot complete."""
    from qf_core import jobs

    tid = world["tenants"]["plant-a"]["id"]
    _enqueue(worker_eng, tid, "investigate")
    a = jobs.acquire(worker_eng, "worker-a", lease_s=1)
    assert a is not None
    time.sleep(1.2)
    b = jobs.acquire(worker_eng, "worker-b", lease_s=30)
    assert b is not None and b.job_id == a.job_id and b.generation == a.generation + 1
    with pytest.raises(jobs.LeaseLost):
        with tenant_tx(worker_eng, tid) as c:
            jobs.complete(c, a, {"from": "a"})
    with pytest.raises(jobs.LeaseLost):
        jobs.heartbeat(worker_eng, a, 30)
    with tenant_tx(worker_eng, tid) as c:
        jobs.complete(c, b, {"from": "b"})
    with system_tx(worker_eng) as c:
        row = one(c, "SELECT status, result FROM jobs WHERE id = :i", {"i": a.job_id})
    assert row == {"status": "succeeded", "result": {"from": "b"}}


def test_expired_lease_exhausts_attempts_visibly(world: dict[str, Any], worker_eng: Any) -> None:
    from qf_core import jobs

    tid = world["tenants"]["plant-a"]["id"]
    with tenant_tx(worker_eng, tid) as c:
        jid = jobs.enqueue(c, tenant_id=tid, kind="investigate", payload={}, created_by=None, max_attempts=1)
    assert jobs.acquire(worker_eng, "w1", lease_s=1) is not None
    time.sleep(1.2)
    assert jobs.acquire(worker_eng, "w2", lease_s=1) is None
    with system_tx(worker_eng) as c:
        row = one(c, "SELECT status, error FROM jobs WHERE id = :i", {"i": jid})
    assert row["status"] == "failed" and row["error"]["code"] == "ATTEMPTS_EXHAUSTED"


def test_one_active_replay_per_tenant(world: dict[str, Any], worker_eng: Any) -> None:
    from qf_core.errors import QFError

    tid = world["tenants"]["plant-a"]["id"]
    _enqueue(worker_eng, tid, "replay")
    with pytest.raises(QFError) as ei:
        _enqueue(worker_eng, tid, "replay")
    assert ei.value.code == "QUOTA_EXCEEDED"
    _enqueue(worker_eng, world["tenants"]["plant-b"]["id"], "replay")  # other tenant unaffected


def test_skip_locked_gives_distinct_jobs(world: dict[str, Any], worker_eng: Any) -> None:
    from qf_core import jobs

    tid = world["tenants"]["plant-a"]["id"]
    for _ in range(3):
        _enqueue(worker_eng, tid, "investigate")
    leases = [jobs.acquire(worker_eng, f"w{i}", 30) for i in range(4)]
    got = [x.job_id for x in leases if x]
    assert len(got) == 3 == len(set(got))


def test_dataset_upload_validation_and_invalid_file(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    from tests.fixtures import synthetic_ai4i_csv

    h = login(client, "a_engineer")
    r = client.post(
        "/api/v1/datasets",
        data={"name": "synthetic"},
        files={"file": ("s.csv", synthetic_ai4i_csv(300, seed=4), "text/csv")},
        headers=h,
    )
    assert r.status_code == 202, r.text
    ds = r.json()
    assert ds["status"] == "queued"
    again = client.post(
        "/api/v1/datasets",
        data={"name": "dup"},
        files={"file": ("s.csv", synthetic_ai4i_csv(300, seed=4), "text/csv")},
        headers=h,
    )
    assert again.status_code == 200 and again.json()["duplicate"] is True
    bad = client.post(
        "/api/v1/datasets",
        data={"name": "bad"},
        files={"file": ("b.csv", b"Type,Torque [Nm],Leak\nM,40,1\n", "text/csv")},
        headers=h,
    )
    run_jobs(worker_eng, ["dataset_validate"])
    good = client.get(f"/api/v1/datasets/{ds['id']}", headers=h).json()
    assert good["status"] == "valid" and good["row_count"] == 300
    assert good["split_manifest"]["counts"]["train"]["rows"] == 180
    assert good["manifest"]["excluded_columns"] == ["UDI", "Product ID", "TWF", "HDF", "PWF", "OSF", "RNF"]
    badd = client.get(f"/api/v1/datasets/{bad.json()['id']}", headers=h).json()
    assert badd["status"] == "invalid"
    assert any(e["column"] == "Leak" for e in badd["validation_errors"]["errors"])
    assert (
        client.post(
            "/api/v1/datasets",
            data={"name": "x"},
            files={"file": ("x.csv", b"a", "text/csv")},
            headers=login(client, "a_viewer"),
        ).status_code
        == 403
    )


def test_small_dataset_training_is_inconclusive_and_final_test_once(
    client: Any, world: dict[str, Any], worker_eng: Any
) -> None:
    from tests.fixtures import synthetic_ai4i_csv

    h, adm = login(client, "a_engineer"), login(client, "a_admin")
    ds = client.post(
        "/api/v1/datasets",
        data={"name": "small"},
        files={"file": ("s.csv", synthetic_ai4i_csv(600, seed=8, positive_rate=0.05), "text/csv")},
        headers=h,
    ).json()
    run_jobs(worker_eng, ["dataset_validate"])
    r = client.post(
        "/api/v1/training-runs",
        json={"dataset_id": ds["id"], "algorithm": "logreg", "max_candidates": 1},
        headers={**h, "Idempotency-Key": "train-small-0001"},
    )
    assert r.status_code == 202, r.text
    r2 = client.post(
        "/api/v1/training-runs",
        json={"dataset_id": ds["id"], "algorithm": "logreg", "max_candidates": 1},
        headers={**h, "Idempotency-Key": "train-small-0001"},
    )
    assert r2.json() == r.json() and r2.headers.get("Idempotent-Replay") == "true"
    r3 = client.post(
        "/api/v1/training-runs",
        json={"dataset_id": ds["id"], "algorithm": "hgb", "max_candidates": 1},
        headers={**h, "Idempotency-Key": "train-small-0001"},
    )
    assert r3.status_code == 409
    assert (
        client.post(
            "/api/v1/training-runs", json={"dataset_id": ds["id"], "algorithm": "logreg"}, headers=h
        ).status_code
        == 422
    )  # Idempotency-Key is required
    run_jobs(worker_eng, ["train"])
    run = client.get(f"/api/v1/training-runs/{r.json()['training_run_id']}", headers=h).json()
    assert run["status"] == "succeeded", run
    mv = run["model_version"]
    ev = client.get(f"/api/v1/evaluations/{run['result']['evaluation_id']}", headers=h).json()
    assert ev["verdict"] == "inconclusive"
    assert ev["report"]["split"] == "validation" and ev["report"]["limitations"]
    assert {g["gate"]: g["status"] for g in ev["gates"]}["sample_sufficiency"] == "inconclusive"
    assert mv["provenance"]["dataset_sha256"] == ds["content_sha256"]
    assert client.post(f"/api/v1/models/{mv['id']}/final-evaluation", headers=h).status_code == 403
    assert client.post(f"/api/v1/models/{mv['id']}/final-evaluation", headers=adm).status_code == 202
    run_jobs(worker_eng, ["final_evaluate"])
    assert client.post(f"/api/v1/models/{mv['id']}/final-evaluation", headers=adm).status_code == 409
    tid = world["tenants"]["plant-a"]["id"]
    with tenant_tx(worker_eng, tid) as c:
        kinds = [
            r["kind"] for r in all_rows(c, "SELECT kind FROM evaluations WHERE model_version_id = :m", {"m": mv["id"]})
        ]
    assert sorted(kinds) == ["final_test", "validation"]


def test_training_lease_lost_publishes_no_model(
    client: Any, world: dict[str, Any], worker_eng: Any, monkeypatch: Any
) -> None:
    """F14: a worker whose lease was taken over cannot register a model version."""
    from tests.fixtures import synthetic_ai4i_csv

    from qf_core import jobs
    from qf_worker import handlers

    h = login(client, "a_engineer")
    ds = client.post(
        "/api/v1/datasets",
        data={"name": "s"},
        files={"file": ("s.csv", synthetic_ai4i_csv(400, seed=9, positive_rate=0.1), "text/csv")},
        headers=h,
    ).json()
    run_jobs(worker_eng, ["dataset_validate"])
    client.post(
        "/api/v1/training-runs",
        json={"dataset_id": ds["id"], "algorithm": "logreg", "max_candidates": 1},
        headers={**h, "Idempotency-Key": "train-fence-0001"},
    )
    lease = jobs.acquire(worker_eng, "stalled", 30, ["train"])
    assert lease is not None
    real = handlers.train_and_evaluate

    def stall_then_lose(*a: Any, **k: Any) -> Any:
        out = real(*a, **k)
        with system_tx(worker_eng) as c:  # simulate expiry + takeover by another worker
            c.execute(
                text("UPDATE jobs SET lease_owner = 'other', lease_generation = lease_generation + 1 WHERE id = :i"),
                {"i": lease.job_id},
            )
        return out

    monkeypatch.setattr(handlers, "train_and_evaluate", stall_then_lose)
    handlers.run(worker_eng, lease)
    with tenant_tx(worker_eng, world["tenants"]["plant-a"]["id"]) as c:
        assert scalar(c, "SELECT count(*) FROM model_versions WHERE NOT is_fixture") == 0
