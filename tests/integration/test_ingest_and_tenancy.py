"""Invariants 1, 2, 6 (durability, idempotency, tenant isolation) against real PostgreSQL + RLS."""

from __future__ import annotations

import threading
import uuid
from typing import Any

import pytest
from sqlalchemy import text

from conftest import drain_direct, login, make_event

pytestmark = pytest.mark.db


def test_accept_returns_202_receipt_with_pinned_version(client: Any, world: dict[str, Any]) -> None:
    h = login(client, "a_engineer")
    ev = make_event()
    r = client.post("/api/v1/events", json=ev, headers=h)
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["status"] == "accepted" and body["duplicate"] is False
    assert body["model_version"]["is_fixture"] is True
    assert body["policy_generation"] == 0
    assert body["observed_at_kind"] == "simulated_event_time"
    assert r.headers["X-Request-Id"]


def test_receipt_progresses_to_processed(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    h = login(client, "a_engineer")
    ev = make_event()
    client.post("/api/v1/events", json=ev, headers=h)
    assert drain_direct(worker_eng) == 1
    rec = client.get(f"/api/v1/receipts/{ev['event_id']}", headers=h).json()
    assert rec["status"] == "processed"
    assert 0 <= rec["prediction"]["score"] <= 1
    assert rec["prediction"]["e2e_latency_ms"] >= 0


def test_same_id_same_content_returns_original_receipt(client: Any, world: dict[str, Any]) -> None:
    h = login(client, "a_engineer")
    ev = make_event()
    a = client.post("/api/v1/events", json=ev, headers=h).json()
    b = client.post("/api/v1/events", json=ev, headers=h)
    assert b.status_code == 202 and b.json()["duplicate"] is True
    assert b.json()["receipt_id"] == a["receipt_id"]
    assert b.headers.get("Idempotent-Replay") == "true"


def test_same_id_different_content_is_409(client: Any, world: dict[str, Any]) -> None:
    h = login(client, "a_engineer")
    ev = make_event()
    client.post("/api/v1/events", json=ev, headers=h)
    ev2 = dict(ev, features={**ev["features"], "torque_nm": 50.0})
    r = client.post("/api/v1/events", json=ev2, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "IDEMPOTENCY_CONFLICT"


def test_concurrent_identical_submissions_converge(client: Any, world: dict[str, Any], app_engine: Any) -> None:
    h = login(client, "a_engineer")
    ev = make_event()
    results: list[Any] = []

    def go() -> None:
        results.append(client.post("/api/v1/events", json=ev, headers=h))

    ts = [threading.Thread(target=go) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert all(r.status_code == 202 for r in results), [r.text for r in results if r.status_code != 202]
    assert len({r.json()["receipt_id"] for r in results}) == 1
    tid = world["tenants"]["plant-a"]["id"]
    from qf_core.db import scalar, tenant_tx

    with tenant_tx(app_engine, tid) as c:
        assert scalar(c, "SELECT count(*) FROM ingest_events WHERE event_id = :e", {"e": ev["event_id"]}) == 1
        assert scalar(c, "SELECT count(*) FROM outbox") == 1


@pytest.mark.parametrize(
    "mutate,code",
    [
        (lambda e: e["features"].update(machine_failure=1), "INVALID_INPUT"),
        (lambda e: e.update(tenant_id=str(uuid.uuid4())), "INVALID_INPUT"),
        (lambda e: e["features"].update(type="Z"), "INVALID_INPUT"),
        (lambda e: e.update(observed_at="2999-01-01T00:00:00Z"), "INVALID_INPUT"),
        (lambda e: e["features"].pop("torque_nm"), "INVALID_INPUT"),
    ],
)
def test_invalid_events_are_rejected_without_a_receipt(
    client: Any, world: dict[str, Any], app_engine: Any, mutate: Any, code: str
) -> None:
    h = login(client, "a_engineer")
    ev = make_event()
    mutate(ev)
    r = client.post("/api/v1/events", json=ev, headers=h)
    assert r.status_code == 422 and r.json()["error"]["code"] == code
    assert r.json()["error"].get("details")
    from qf_core.db import scalar, tenant_tx

    with tenant_tx(app_engine, world["tenants"]["plant-a"]["id"]) as c:
        assert scalar(c, "SELECT count(*) FROM ingest_events") == 0


def test_nan_body_rejected(client: Any, world: dict[str, Any]) -> None:
    h = login(client, "a_engineer")
    raw = (
        f'{{"schema_version":1,"event_id":"{uuid.uuid4()}","device_id":"sim-device-0001","observed_at":"2027-01-01T00:00:00Z",'
        '"features":{"type":"M","air_temperature_k":NaN,"process_temperature_k":308,"rotational_speed_rpm":1500,'
        '"torque_nm":40,"tool_wear_min":1}}'
    )
    r = client.post("/api/v1/events", content=raw, headers={**h, "Content-Type": "application/json"})
    assert r.status_code == 422


def test_out_of_distribution_event_is_accepted_with_visible_warning(
    client: Any, world: dict[str, Any], worker_eng: Any
) -> None:
    # Give the champion training ranges so OOD can be computed.
    from qf_core.db import tenant_tx

    tid = world["tenants"]["plant-a"]["id"]
    with tenant_tx(worker_eng, tid) as c:
        c.execute(
            text("""UPDATE model_versions SET feature_schema = jsonb_set(feature_schema, '{training_ranges}',
                          '{"torque_nm": {"min": 3.8, "max": 76.6}}'::jsonb)""")
        )
    h = login(client, "a_engineer")
    r = client.post("/api/v1/events", json=make_event(features={"torque_nm": 150.0}), headers=h)
    assert r.status_code == 202
    assert r.json()["warnings"][0]["code"] == "OUT_OF_TRAINING_RANGE"


def test_viewer_cannot_submit(client: Any, world: dict[str, Any]) -> None:
    r = client.post("/api/v1/events", json=make_event(), headers=login(client, "a_viewer"))
    assert r.status_code == 403 and r.json()["error"]["code"] == "FORBIDDEN"


def test_unauthenticated_rejected(client: Any, world: dict[str, Any]) -> None:
    assert client.post("/api/v1/events", json=make_event()).status_code == 401
    assert client.get("/api/v1/predictions").status_code == 401
    assert client.get("/health/live").status_code == 200


def test_cross_tenant_reads_are_not_found(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    ha, hb = login(client, "a_engineer"), login(client, "b_engineer")
    ev = make_event()
    client.post("/api/v1/events", json=ev, headers=ha)
    drain_direct(worker_eng)
    assert client.get(f"/api/v1/receipts/{ev['event_id']}", headers=hb).status_code == 404
    assert client.get("/api/v1/predictions", headers=hb).json()["items"] == []
    mid = world["tenants"]["plant-a"]["fixture_model_id"]
    assert client.get(f"/api/v1/models/{mid}", headers=hb).status_code == 404


def test_same_event_id_is_independent_per_tenant(client: Any, world: dict[str, Any]) -> None:
    ev = make_event()
    a = client.post("/api/v1/events", json=ev, headers=login(client, "a_engineer"))
    b = client.post(
        "/api/v1/events",
        json=dict(ev, features={**ev["features"], "torque_nm": 10.0}),
        headers=login(client, "b_engineer"),
    )
    assert a.status_code == 202 and b.status_code == 202 and b.json()["duplicate"] is False


def test_rls_under_app_role_without_context_sees_nothing(client: Any, world: dict[str, Any], app_engine: Any) -> None:
    client.post("/api/v1/events", json=make_event(), headers=login(client, "a_engineer"))
    with app_engine.begin() as c:
        assert c.execute(text("SELECT count(*) FROM ingest_events")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM predictions")).scalar() == 0
        assert c.execute(text("SELECT count(*) FROM audit_events")).scalar() == 0


def test_rls_blocks_cross_tenant_write(world: dict[str, Any], app_engine: Any) -> None:
    from sqlalchemy.exc import ProgrammingError

    from qf_core.db import tenant_tx

    a, b = world["tenants"]["plant-a"]["id"], world["tenants"]["plant-b"]["id"]
    with pytest.raises(ProgrammingError, match="row-level security"):
        with tenant_tx(app_engine, a) as c:
            c.execute(
                text(
                    "INSERT INTO incidents (tenant_id, title, kind, severity, dedupe_key) "
                    "VALUES (:b, 'x', 'manual', 'info', 'k')"
                ),
                {"b": b},
            )


def test_pooled_connection_does_not_leak_tenant_context(world: dict[str, Any]) -> None:
    from sqlalchemy import create_engine

    from conftest import APP_URL
    from qf_core.db import tenant_tx

    eng = create_engine(APP_URL, pool_size=1, max_overflow=0)  # force reuse of the same physical connection
    a = world["tenants"]["plant-a"]["id"]
    with tenant_tx(eng, a) as c:
        pid1 = c.execute(text("SELECT pg_backend_pid()")).scalar()
        assert c.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar() == str(a)
    with eng.begin() as c:
        pid2 = c.execute(text("SELECT pg_backend_pid()")).scalar()
        assert pid1 == pid2
        assert (c.execute(text("SELECT current_setting('app.tenant_id', true)")).scalar() or "") == ""
        assert c.execute(text("SELECT count(*) FROM model_versions")).scalar() == 0


def test_app_role_cannot_modify_audit_history(world: dict[str, Any], app_engine: Any, client: Any) -> None:
    from sqlalchemy.exc import ProgrammingError

    from qf_core.db import tenant_tx

    client.post("/api/v1/events", json=make_event(), headers=login(client, "a_engineer"))
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_tx(app_engine, world["tenants"]["plant-a"]["id"]) as c:
            c.execute(text("DELETE FROM audit_events"))
    with pytest.raises(ProgrammingError, match="permission denied"):
        with tenant_tx(app_engine, world["tenants"]["plant-a"]["id"]) as c:
            c.execute(text("UPDATE audit_events SET action = 'x'"))


def test_app_role_has_no_bypassrls(app_engine: Any) -> None:
    with app_engine.begin() as c:
        row = c.execute(text("SELECT rolbypassrls, rolsuper FROM pg_roles WHERE rolname = current_user")).one()
    assert row == (False, False)


def test_backlog_limit_rejects_visibly(client: Any, world: dict[str, Any], monkeypatch: Any) -> None:
    from qf_core.settings import get_settings

    h = login(client, "a_engineer")
    client.post("/api/v1/events", json=make_event(), headers=h)
    monkeypatch.setattr(get_settings(), "outbox_stop_pending", 1)
    r = client.post("/api/v1/events", json=make_event(), headers=h)
    assert r.status_code == 503 and r.json()["error"]["code"] == "BACKLOG_LIMIT"
    assert int(r.headers["Retry-After"]) > 0


def test_tenant_quota_is_429(client: Any, world: dict[str, Any], monkeypatch: Any) -> None:
    from qf_core.settings import get_settings

    h = login(client, "a_engineer")
    client.post("/api/v1/events", json=make_event(), headers=h)
    monkeypatch.setattr(get_settings(), "tenant_pending_quota", 1)
    r = client.post("/api/v1/events", json=make_event(), headers=h)
    assert r.status_code == 429 and r.json()["error"]["code"] == "QUOTA_EXCEEDED"


def test_duplicate_retry_still_returns_receipt_under_backlog(
    client: Any, world: dict[str, Any], monkeypatch: Any
) -> None:
    from qf_core.settings import get_settings

    h = login(client, "a_engineer")
    ev = make_event()
    client.post("/api/v1/events", json=ev, headers=h)
    monkeypatch.setattr(get_settings(), "outbox_stop_pending", 1)
    r = client.post("/api/v1/events", json=ev, headers=h)
    assert r.status_code == 202 and r.json()["duplicate"] is True


def test_predictions_pagination(client: Any, world: dict[str, Any], worker_eng: Any) -> None:
    h = login(client, "a_engineer")
    for i in range(7):
        client.post("/api/v1/events", json=make_event(device_id=f"sim-device-{i:04d}"), headers=h)
    drain_direct(worker_eng)
    seen, cursor = [], None
    while True:
        r = client.get("/api/v1/predictions", params={"limit": 3, **({"cursor": cursor} if cursor else {})}, headers=h)
        page = r.json()
        seen += [p["id"] for p in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(seen) == 7 == len(set(seen))
