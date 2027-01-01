"""Invariants 7 and 3 (approval integrity, fixed routing), rollback semantics, alias mutation (F10-F12)."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import text

from conftest import drain_direct, login, make_event, run_jobs
from qf_core.db import all_rows, one, tenant_tx

pytestmark = pytest.mark.db


def _trained_candidate(worker_eng: Any, tid: Any, name: str = "hgb", verdict: str = "pass") -> str:
    """Register a trained-looking model (artifact = fixture spec) with a validation evaluation."""
    import os
    import tempfile

    from qf_core.artifacts import get_store
    from qf_core.canonical import file_sha256
    from qf_ml.models import write_fixture

    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "m.json")
        write_fixture(p)
        with open(p) as fh:
            spec = json.load(fh)
        with open(p, "w") as fh:
            json.dump({**spec, "test_model_name": name}, fh)  # distinct digest per model
        sha = file_sha256(p)
        uri = get_store().put_file(p, f"tenants/{tid}/models/{name}/v1/{sha}.json")
    with tenant_tx(worker_eng, tid) as c:
        mv = one(
            c,
            """INSERT INTO model_versions (tenant_id, name, version, algorithm, is_fixture, artifact_uri,
                          artifact_sha256, threshold, feature_schema, mlflow_model_name, mlflow_model_version)
                       VALUES (:t, :n, 1, 'fixture', false, :u, :h, 0.5, '{}'::jsonb, :mn, '1') RETURNING id""",
            {"t": tid, "n": name, "u": uri, "h": sha, "mn": f"reg-{name}"},
        )
        c.execute(
            text("""INSERT INTO evaluations (tenant_id, model_version_id, kind, verdict, report, gates)
                          VALUES (:t, :m, 'validation', :v, '{"counts": {"positive": 45, "negative": 1955}}'::jsonb,
                          '[]'::jsonb)"""),
            {"t": tid, "m": mv["id"], "v": verdict},
        )
    return str(mv["id"])


def _propose(client: Any, h: dict[str, str], key: str, **body: Any) -> Any:
    body.setdefault("reason", "test")
    return client.post("/api/v1/release-proposals", json=body, headers={**h, "Idempotency-Key": key})


def _approve(client: Any, h: dict[str, str], prop: dict[str, Any], decision: str = "approved") -> Any:
    return client.post(
        "/api/v1/approvals",
        json={"proposal_id": prop["id"], "content_digest": prop["content_digest"], "decision": decision},
        headers=h,
    )


def _canary(client: Any, world: dict[str, Any], worker_eng: Any) -> tuple[str, dict[str, Any], str]:
    tid = world["tenants"]["plant-a"]["id"]
    cand = _trained_candidate(worker_eng, tid)
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    prop = _propose(
        client, eng, "canary-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    assert prop["status"] == "pending_approval", prop
    assert _approve(client, adm, prop).status_code == 201
    res = client.post(f"/api/v1/actions/{prop['id']}/execute", headers=adm)
    assert res.status_code == 200, res.text
    return cand, res.json(), prop["id"]


def test_full_canary_then_rollback_preserves_past_assignments(
    client: Any, world: dict[str, Any], worker_eng: Any
) -> None:
    tid = world["tenants"]["plant-a"]["id"]
    _cand, res, _ = _canary(client, world, worker_eng)
    assert res["generation"] == 1 and res["idempotent_replay"] is False
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    events = [make_event(device_id=f"sim-device-{i:04d}") for i in range(200)]
    for e in events:
        assert client.post("/api/v1/events", json=e, headers=eng).status_code == 202
    drain_direct(worker_eng)
    with tenant_tx(worker_eng, tid) as c:
        before = {
            str(r["event_id"]): (str(r["model_version_id"]), r["policy_generation"], r["cohort"])
            for r in all_rows(c, "SELECT event_id, model_version_id, policy_generation, cohort FROM predictions")
        }
    cohorts = [v[2] for v in before.values()]
    assert 0 < cohorts.count("candidate") < 60 and all(v[1] == 1 for v in before.values())

    rb = _propose(client, eng, "rollback-0001", action_type="rollback").json()
    _approve(client, adm, rb)
    out = client.post(f"/api/v1/actions/{rb['id']}/execute", headers=adm).json()
    assert out["generation"] == 2 and out["snapshot"]["candidate"] is None

    new = make_event(device_id=next(e["device_id"] for e in events if before[e["event_id"]][2] == "candidate"))
    r = client.post("/api/v1/events", json=new, headers=eng).json()
    assert r["cohort"] == "champion" and r["policy_generation"] == 2
    with tenant_tx(worker_eng, tid) as c:
        after = {
            str(r["event_id"]): (str(r["model_version_id"]), r["policy_generation"], r["cohort"])
            for r in all_rows(c, "SELECT event_id, model_version_id, policy_generation, cohort FROM predictions")
        }
    assert all(after[k] == v for k, v in before.items())
    statuses = {p["id"]: p["status"] for p in client.get("/api/v1/release-proposals", headers=adm).json()["items"]}
    assert statuses[rb["id"]] == "active"
    assert "rolled_back" in statuses.values()


def test_execute_is_idempotent(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    _cand, res, pid = _canary(client, world, worker_eng)
    adm = login(client, "a_admin")
    again = client.post(f"/api/v1/actions/{pid}/execute", headers=adm).json()
    assert again["idempotent_replay"] is True and again["generation"] == res["generation"]
    hist = client.get("/api/v1/release-policies", headers=adm).json()["items"]
    assert [p["generation"] for p in hist] == [1, 0]


def test_stale_generation_is_rejected(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    tid = world["tenants"]["plant-a"]["id"]
    c1, c2 = _trained_candidate(worker_eng, tid, "hgb"), _trained_candidate(worker_eng, tid, "rf")
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    p1 = _propose(
        client, eng, "stale-p1-0001", action_type="release_change", candidate_version_id=c1, candidate_percent=10
    ).json()
    p2 = _propose(
        client, eng, "stale-p2-0001", action_type="release_change", candidate_version_id=c2, candidate_percent=10
    ).json()
    _approve(client, adm, p1), _approve(client, adm, p2)
    assert client.post(f"/api/v1/actions/{p1['id']}/execute", headers=adm).status_code == 200
    r = client.post(f"/api/v1/actions/{p2['id']}/execute", headers=adm)
    assert r.status_code == 409 and r.json()["error"]["code"] == "STALE_APPROVAL"
    detail = client.get(f"/api/v1/release-proposals/{p2['id']}", headers=adm).json()
    assert detail["status"] == "stale" and detail["attempts"][-1]["outcome"] == "stale"
    assert client.get("/api/v1/release-policies/current", headers=adm).json()["candidate_version_id"] == c1


def test_modified_content_after_approval_is_rejected(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    from sqlalchemy import create_engine

    from conftest import ADMIN_URL, TEST_DB

    superuser = create_engine(ADMIN_URL.rsplit("/", 1)[0] + f"/{TEST_DB}")
    tid = world["tenants"]["plant-a"]["id"]
    cand = _trained_candidate(worker_eng, tid)
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    p = _propose(
        client, eng, "tamper-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    _approve(client, adm, p)
    with superuser.begin() as c:  # simulate tampering below the application (superuser bypasses RLS)
        c.execute(
            text(
                "UPDATE action_proposals SET content = jsonb_set(content, '{target,candidate_percent}', '50')"
                " WHERE id = :i"
            ),
            {"i": p["id"]},
        )
    r = client.post(f"/api/v1/actions/{p['id']}/execute", headers=adm)
    assert r.status_code == 409 and r.json()["error"]["code"] == "STALE_APPROVAL"


def test_approval_must_match_digest(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    cand = _trained_candidate(worker_eng, world["tenants"]["plant-a"]["id"])
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    p = _propose(
        client, eng, "digest-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    r = client.post(
        "/api/v1/approvals",
        json={"proposal_id": p["id"], "content_digest": "a" * 64, "decision": "approved"},
        headers=adm,
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "STALE_APPROVAL"


def test_expired_approval_is_rejected(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    tid = world["tenants"]["plant-a"]["id"]
    cand = _trained_candidate(worker_eng, tid)
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    p = _propose(
        client, eng, "expire-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    _approve(client, adm, p)
    with tenant_tx(worker_eng, tid) as c:
        c.execute(
            text("UPDATE approvals SET expires_at = now() - interval '1 second' WHERE proposal_id = :p"), {"p": p["id"]}
        )
    r = client.post(f"/api/v1/actions/{p['id']}/execute", headers=adm)
    assert r.status_code == 409 and "expired" in r.json()["error"]["message"].lower()


def test_roles_and_unapproved_execution(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    cand = _trained_candidate(worker_eng, world["tenants"]["plant-a"]["id"])
    eng, adm, view = login(client, "a_engineer"), login(client, "a_admin"), login(client, "a_viewer")
    assert (
        _propose(
            client, view, "role-v-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
        ).status_code
        == 403
    )
    p = _propose(
        client, eng, "role-e-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    assert _approve(client, eng, p).status_code == 403
    assert client.post(f"/api/v1/actions/{p['id']}/execute", headers=adm).status_code == 409  # not approved
    _approve(client, adm, p)
    r = client.post(f"/api/v1/actions/{p['id']}/execute", headers=eng)
    assert r.status_code == 403
    attempts = client.get(f"/api/v1/release-proposals/{p['id']}", headers=adm).json()["attempts"]
    assert [a["outcome"] for a in attempts] == ["rejected", "rejected"]


def test_other_tenant_admin_cannot_execute(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    cand = _trained_candidate(worker_eng, world["tenants"]["plant-a"]["id"])
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    p = _propose(
        client, eng, "xtenant-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    _approve(client, adm, p)
    r = client.post(f"/api/v1/actions/{p['id']}/execute", headers=login(client, "b_admin"))
    assert r.status_code == 404


def test_gate_failure_requires_visible_exception(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    cand = _trained_candidate(worker_eng, world["tenants"]["plant-a"]["id"], verdict="inconclusive")
    eng = login(client, "a_engineer")
    r = _propose(
        client, eng, "gate-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    )
    assert r.status_code == 422 and "exception" in r.json()["error"]["message"]
    r = _propose(
        client,
        eng,
        "gate-0002",
        action_type="release_change",
        candidate_version_id=cand,
        candidate_percent=10,
        gate_exception_reason="demo-only: small sample",
    )
    assert r.status_code == 201
    assert r.json()["evaluation_verdict"] == "inconclusive"
    assert r.json()["content"]["target"]["gate_exception_reason"] == "demo-only: small sample"


def test_fixture_cannot_be_canaried_and_canary_starts_at_10(
    client: Any, world: dict[str, Any], worker_eng: Any
) -> None:
    tid = world["tenants"]["plant-a"]["id"]
    eng = login(client, "a_engineer")
    cand = _trained_candidate(worker_eng, tid)
    assert (
        _propose(
            client, eng, "pct-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=25
        ).status_code
        == 422
    )
    fx = _trained_candidate(worker_eng, tid, "other")
    with tenant_tx(worker_eng, tid) as c:
        c.execute(text("UPDATE model_versions SET is_fixture = true WHERE id = :i"), {"i": fx})
    assert (
        _propose(
            client, eng, "pct-0002", action_type="release_change", candidate_version_id=fx, candidate_percent=10
        ).status_code
        == 422
    )


def test_corrupt_candidate_artifact_blocks_activation(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    """F11: failed verification, no activation, champion remains."""
    tid = world["tenants"]["plant-a"]["id"]
    cand = _trained_candidate(worker_eng, tid)
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    p = _propose(
        client, eng, "corrupt-0001", action_type="release_change", candidate_version_id=cand, candidate_percent=10
    ).json()
    _approve(client, adm, p)
    from qf_core.artifacts import get_store

    with tenant_tx(worker_eng, tid) as c:
        uri = one(c, "SELECT artifact_uri FROM model_versions WHERE id = :i", {"i": cand})["artifact_uri"]
    path = get_store()._path(uri)  # type: ignore[attr-defined]
    path.write_text("corrupted")
    r = client.post(f"/api/v1/actions/{p['id']}/execute", headers=adm)
    assert r.status_code == 503 and r.json()["error"]["code"] == "MODEL_UNAVAILABLE"
    cur = client.get("/api/v1/release-policies/current", headers=adm).json()
    assert cur["generation"] == 0 and cur["candidate_version_id"] is None
    assert client.get(f"/api/v1/release-proposals/{p['id']}", headers=adm).json()["status"] == "failed"


def test_alias_resolves_once_and_moving_it_does_not_change_assignments(
    client: Any, world: dict[str, Any], worker_eng: Any
) -> None:
    """F10: a mutable registry alias is resolved to an immutable version at proposal time."""
    from qf_core.registry import InMemoryRegistry, set_registry

    tid = world["tenants"]["plant-a"]["id"]
    v1 = _trained_candidate(worker_eng, tid, "hgb")
    reg = InMemoryRegistry()
    reg.set_alias("reg-hgb", "challenger", "1")
    set_registry(reg)
    try:
        eng, adm = login(client, "a_engineer"), login(client, "a_admin")
        p = _propose(
            client,
            eng,
            "alias-0001",
            action_type="release_change",
            candidate_alias={"mlflow_model_name": "reg-hgb", "alias": "challenger"},
            candidate_percent=10,
        ).json()
        assert p["content"]["target"]["candidate_version_id"] == v1
        reg.set_alias("reg-hgb", "challenger", "2")  # alias moves after proposal
        _approve(client, adm, p)
        client.post(f"/api/v1/actions/{p['id']}/execute", headers=adm)
        for i in range(60):
            client.post("/api/v1/events", json=make_event(device_id=f"sim-device-{i:04d}"), headers=eng)
        drain_direct(worker_eng)
        with tenant_tx(worker_eng, tid) as c:
            models = {
                str(r["model_version_id"])
                for r in all_rows(c, "SELECT DISTINCT model_version_id FROM predictions WHERE cohort = 'candidate'")
            }
        assert models == {v1}
    finally:
        set_registry(None)


def test_backfill_creates_new_run_and_preserves_prior_results(
    client: Any, world: dict[str, Any], worker_eng: Any
) -> None:
    tid = world["tenants"]["plant-a"]["id"]
    eng, adm = login(client, "a_engineer"), login(client, "a_admin")
    mid = world["tenants"]["plant-a"]["fixture_model_id"]
    client.post("/api/v1/demo/faults", json={"model_version_id": mid, "error_rate": 1.0}, headers=adm)
    evs = [make_event(device_id=f"sim-device-{i:04d}") for i in range(5)]
    for e in evs:
        client.post("/api/v1/events", json=e, headers=eng)
    drain_direct(worker_eng)
    client.delete(f"/api/v1/demo/faults/{mid}", headers=adm)
    ok = make_event()
    client.post("/api/v1/events", json=ok, headers=eng)
    drain_direct(worker_eng)
    p = _propose(
        client, eng, "backfill-0001", action_type="backfill", model_version_id=mid, event_limit=100, only_failed=True
    ).json()
    assert p["status"] == "pending_approval", p
    _approve(client, adm, p)
    res = client.post(f"/api/v1/actions/{p['id']}/execute", headers=adm).json()
    run_jobs(worker_eng, ["backfill"])
    drain_direct(worker_eng)
    with tenant_tx(worker_eng, tid) as c:
        rows = all_rows(c, "SELECT processing_run_id, count(*) AS n FROM predictions GROUP BY processing_run_id")
        by_run = {str(r["processing_run_id"]): r["n"] for r in rows}
    assert by_run[res["processing_run_id"]] == 5  # only failed events rescored
    assert sum(by_run.values()) == 6
    # Re-running the same backfill job is idempotent (no new assignments, no duplicate predictions).
    from qf_core import jobs
    from qf_worker.handlers import backfill

    with tenant_tx(worker_eng, tid) as c:
        payload = one(c, "SELECT payload FROM jobs WHERE id = :j", {"j": res["job_id"]})["payload"]
        jid = jobs.enqueue(c, tenant_id=tid, kind="backfill", payload=payload, created_by=None)
    lease = jobs.acquire(worker_eng, "again", 30, ["backfill"])
    assert lease and lease.job_id == jid
    assert backfill(worker_eng, lease)["assigned"] == 0


def test_audit_trail_reconstructs_release(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    _canary(client, world, worker_eng)
    items = client.get("/api/v1/audit-events", headers=login(client, "a_viewer")).json()["items"]
    actions = [i["action"] for i in items]
    for a in ("proposal.created", "proposal.approved", "action.execute"):
        assert a in actions
    assert all(i["actor"] for i in items if i["action"].startswith("proposal"))
    assert "password" not in json.dumps(items)
