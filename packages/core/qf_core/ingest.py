"""Durable event acceptance.

One transaction writes the event, its fixed processing assignment, and an outbox record.
The caller returns 202 only after that transaction commits. The release head row is read
``FOR SHARE`` so an assignment always references a committed policy generation; the
release executor takes ``FOR UPDATE`` on the same row before writing a new generation.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, text

from qf_contracts import NUMERIC_FEATURES, ContractError, validate_event

from . import cohort
from .canonical import content_digest
from .db import one, scalar
from .errors import QFError
from .settings import get_settings


def parse_observed_at(value: str) -> datetime:
    try:
        ts = datetime.fromisoformat(value)
    except ValueError as exc:
        raise QFError(
            "INVALID_INPUT",
            "observed_at is not an RFC 3339 timestamp",
            details=[{"path": "$.observed_at", "message": "invalid timestamp"}],
        ) from exc
    if ts.tzinfo is None:
        raise QFError(
            "INVALID_INPUT",
            "observed_at must include a UTC offset",
            details=[{"path": "$.observed_at", "message": "timezone required"}],
        )
    return ts.astimezone(UTC)


def ensure_canonical_run(conn: Connection, tenant_id: str) -> uuid.UUID:
    rid = scalar(conn, "SELECT id FROM processing_runs WHERE tenant_id = :t AND kind = 'canonical'", {"t": tenant_id})
    if rid:
        return uuid.UUID(str(rid))
    conn.execute(
        text(
            "INSERT INTO processing_runs (tenant_id, kind, purpose) VALUES (:t, 'canonical', 'canonical ingestion')"
            " ON CONFLICT DO NOTHING"
        ),
        {"t": tenant_id},
    )
    rid = scalar(conn, "SELECT id FROM processing_runs WHERE tenant_id = :t AND kind = 'canonical'", {"t": tenant_id})
    return uuid.UUID(str(rid))


def backlog_state(conn: Connection) -> dict[str, Any]:
    s = get_settings()
    row = one(conn, "SELECT pending, oldest_age_s FROM qf_outbox_stats()")
    assert row is not None
    pending, age = int(row["pending"]), float(row["oldest_age_s"])
    level = "ok"
    if pending >= s.outbox_stop_pending:
        level = "stopped"
    elif pending >= s.outbox_warning_pending or age > s.outbox_warning_age_s:
        level = "warning"
    return {
        "pending": pending,
        "oldest_age_s": round(age, 2),
        "level": level,
        "warning_pending": s.outbox_warning_pending,
        "stop_pending": s.outbox_stop_pending,
        "warning_age_s": s.outbox_warning_age_s,
    }


def _admission(conn: Connection) -> None:
    s = get_settings()
    state = backlog_state(conn)
    if state["level"] == "stopped":
        raise QFError(
            "BACKLOG_LIMIT",
            f"Admission stopped: {state['pending']} undelivered events exceed the "
            f"{s.outbox_stop_pending} safety limit. The event was not accepted.",
            retry_after_s=30,
            details=state,
        )
    tenant_pending = int(scalar(conn, "SELECT count(*) FROM outbox WHERE published_at IS NULL") or 0)
    if tenant_pending >= s.tenant_pending_quota:
        raise QFError(
            "QUOTA_EXCEEDED",
            f"Tenant backlog quota of {s.tenant_pending_quota} pending events reached.",
            retry_after_s=15,
        )


def ood_warnings(features: dict[str, Any], training_ranges: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not training_ranges:
        return []
    out = []
    for k in NUMERIC_FEATURES:
        r = training_ranges.get(k)
        if r and not r["min"] <= float(features[k]) <= r["max"]:
            out.append(
                {
                    "code": "OUT_OF_TRAINING_RANGE",
                    "feature": k,
                    "value": features[k],
                    "training_min": r["min"],
                    "training_max": r["max"],
                    "message": f"{k} is valid but outside the champion's training range",
                }
            )
    return out


def receipt(conn: Connection, tenant_id: str, event_id: str) -> dict[str, Any] | None:
    row = one(
        conn,
        """
        SELECT e.id AS receipt_id, e.event_id, e.device_id, e.observed_at, e.accepted_at, e.payload_hash,
               e.warnings, e.trace_id, e.source,
               a.id AS assignment_id, a.processing_run_id, a.policy_generation, a.cohort, a.status AS a_status,
               a.attempts, a.last_error, a.processed_at,
               m.id AS model_version_id, m.name AS model_name, m.version AS model_version, m.is_fixture,
               o.published_at,
               p.score, p.predicted_label, p.threshold, p.e2e_latency_ms, p.scored_at
        FROM ingest_events e
        JOIN processing_runs r ON r.tenant_id = e.tenant_id AND r.kind = 'canonical'
        JOIN processing_assignments a ON a.tenant_id = e.tenant_id AND a.event_id = e.event_id
             AND a.processing_run_id = r.id
        JOIN model_versions m ON m.id = a.model_version_id
        LEFT JOIN outbox o ON o.assignment_id = a.id
        LEFT JOIN predictions p ON p.assignment_id = a.id AND p.model_version_id = a.model_version_id
        WHERE e.tenant_id = :t AND (e.event_id = CAST(:e AS uuid) OR e.id = CAST(:e AS uuid))
        """,
        {"t": tenant_id, "e": event_id},
    )
    if row is None:
        return None
    if row["a_status"] == "processed":
        status = "processed"
    elif row["a_status"] == "failed":
        status = "intervention_required"
    elif row["published_at"] is None:
        status = "accepted"
    else:
        status = "queued"
    return {
        "receipt_id": str(row["receipt_id"]),
        "event_id": str(row["event_id"]),
        "status": status,
        "device_id": row["device_id"],
        "observed_at": row["observed_at"].isoformat(),
        "observed_at_kind": "simulated_event_time",
        "accepted_at": row["accepted_at"].isoformat(),
        "payload_hash": row["payload_hash"],
        "source": row["source"],
        "processing_run_id": str(row["processing_run_id"]),
        "policy_generation": row["policy_generation"],
        "cohort": row["cohort"],
        "model_version": {
            "id": str(row["model_version_id"]),
            "name": row["model_name"],
            "version": row["model_version"],
            "is_fixture": row["is_fixture"],
        },
        "warnings": row["warnings"],
        "trace_id": row["trace_id"],
        "attempts": row["attempts"],
        "last_error": row["last_error"],
        "prediction": None
        if row["score"] is None
        else {
            "score": row["score"],
            "predicted_label": row["predicted_label"],
            "threshold": row["threshold"],
            "e2e_latency_ms": row["e2e_latency_ms"],
            "scored_at": row["scored_at"].isoformat(),
        },
    }


def accept_event(
    conn: Connection,
    *,
    tenant_id: str,
    actor_id: str | None,
    doc: dict[str, Any],
    request_id: str | None,
    trace_id: str | None = None,
    traceparent: str | None = None,
    source: str = "api",
    replay_job_id: str | None = None,
) -> tuple[dict[str, Any], bool]:
    """Accept one event. Returns (receipt, was_duplicate). Raises QFError for rejections."""
    try:
        validate_event(doc)
    except ContractError as exc:
        raise QFError("INVALID_INPUT", "Event does not match reading_event.v1", details=exc.errors) from exc
    observed = parse_observed_at(doc["observed_at"])
    s = get_settings()
    if observed > datetime.now(UTC) + timedelta(seconds=s.event_max_future_skew_s):
        raise QFError(
            "INVALID_INPUT",
            "observed_at is too far in the future",
            details=[{"path": "$.observed_at", "message": f"more than {s.event_max_future_skew_s}s ahead"}],
        )
    payload_hash = content_digest(doc)
    event_id = doc["event_id"].lower()

    existing = one(
        conn,
        "SELECT payload_hash FROM ingest_events WHERE tenant_id = :t AND event_id = :e",
        {"t": tenant_id, "e": event_id},
    )
    if existing is not None:
        return _duplicate(conn, tenant_id, event_id, payload_hash, existing["payload_hash"])

    _admission(conn)

    head = one(conn, "SELECT generation, policy_id FROM release_heads WHERE tenant_id = :t FOR SHARE", {"t": tenant_id})
    if head is None:
        raise QFError(
            "MODEL_UNAVAILABLE",
            "No active release policy for this tenant; nothing can score events yet.",
            retry_after_s=60,
        )
    pol = one(
        conn,
        """SELECT p.generation, p.champion_version_id, p.candidate_version_id, p.candidate_percent, p.assignment_salt,
                  m.feature_schema AS champion_schema
           FROM release_policies p JOIN model_versions m ON m.id = p.champion_version_id
           WHERE p.id = :id""",
        {"id": head["policy_id"]},
    )
    assert pol is not None
    c = cohort.assign(
        tenant_id,
        doc["device_id"],
        pol["assignment_salt"],
        pol["candidate_percent"],
        pol["candidate_version_id"] is not None,
    )
    model_version_id = pol["candidate_version_id"] if c == "candidate" else pol["champion_version_id"]
    warnings = ood_warnings(doc["features"], (pol["champion_schema"] or {}).get("training_ranges"))
    run_id = ensure_canonical_run(conn, tenant_id)

    ins = one(
        conn,
        """
        INSERT INTO ingest_events (tenant_id, event_id, device_id, observed_at, schema_version, dataset_version,
                                   features, payload_hash, warnings, source, replay_job_id, accepted_by,
                                   request_id, trace_id)
        VALUES (:t, :e, :d, :o, :sv, :dv, CAST(:f AS jsonb), :h, CAST(:w AS jsonb), :src, :rj, :a, :r, :tr)
        ON CONFLICT (tenant_id, event_id) DO NOTHING
        RETURNING id, accepted_at
        """,
        {
            "t": tenant_id,
            "e": event_id,
            "d": doc["device_id"],
            "o": observed,
            "sv": doc["schema_version"],
            "dv": doc.get("dataset_version"),
            "f": json.dumps(doc["features"]),
            "h": payload_hash,
            "w": json.dumps(warnings),
            "src": source,
            "rj": replay_job_id,
            "a": actor_id,
            "r": request_id,
            "tr": trace_id,
        },
    )
    if ins is None:
        # A concurrent transaction committed the same event ID first.
        prior = one(
            conn,
            "SELECT payload_hash FROM ingest_events WHERE tenant_id = :t AND event_id = :e",
            {"t": tenant_id, "e": event_id},
        )
        assert prior is not None
        return _duplicate(conn, tenant_id, event_id, payload_hash, prior["payload_hash"])

    assignment_id = uuid.uuid4()
    conn.execute(
        text(
            "INSERT INTO processing_assignments (id, tenant_id, processing_run_id, event_id, model_version_id,"
            " policy_generation, cohort) VALUES (:id, :t, :r, :e, :m, :g, :c)"
        ),
        {
            "id": assignment_id,
            "t": tenant_id,
            "r": run_id,
            "e": event_id,
            "m": model_version_id,
            "g": pol["generation"],
            "c": c,
        },
    )
    enqueue_outbox(
        conn,
        tenant_id=tenant_id,
        event_id=event_id,
        device_id=doc["device_id"],
        payload_hash=payload_hash,
        run_id=str(run_id),
        assignment_id=str(assignment_id),
        model_version_id=str(model_version_id),
        generation=pol["generation"],
        traceparent=traceparent,
    )
    r = receipt(conn, tenant_id, event_id)
    assert r is not None
    return r, False


def enqueue_outbox(
    conn: Connection,
    *,
    tenant_id: str,
    event_id: str,
    device_id: str,
    payload_hash: str,
    run_id: str,
    assignment_id: str,
    model_version_id: str,
    generation: int,
    traceparent: str | None,
) -> None:
    s = get_settings()
    message_id = str(uuid.uuid4())
    envelope = {
        "envelope_version": 1,
        "message_id": message_id,
        "tenant_id": str(tenant_id),
        "event_id": str(event_id),
        "payload_hash": payload_hash,
        "processing_run_id": run_id,
        "assignment_id": assignment_id,
        "model_version_id": str(model_version_id),
        "policy_generation": int(generation),
    }
    conn.execute(
        text(
            "INSERT INTO outbox (id, tenant_id, assignment_id, topic, message_key, payload, headers)"
            " VALUES (:id, :t, :a, :topic, :k, CAST(:p AS jsonb), CAST(:h AS jsonb))"
        ),
        {
            "id": message_id,
            "t": tenant_id,
            "a": assignment_id,
            "topic": s.kafka_topic,
            "k": f"{tenant_id}:{device_id}",
            "p": json.dumps(envelope),
            "h": json.dumps({"traceparent": traceparent} if traceparent else {}),
        },
    )


def _duplicate(
    conn: Connection, tenant_id: str, event_id: str, new_hash: str, old_hash: str
) -> tuple[dict[str, Any], bool]:
    if new_hash != old_hash:
        raise QFError(
            "IDEMPOTENCY_CONFLICT",
            "An event with this event_id was already accepted with different content.",
            details={"event_id": event_id, "original_payload_hash": old_hash, "submitted_payload_hash": new_hash},
        )
    r = receipt(conn, tenant_id, event_id)
    assert r is not None
    return r, True
