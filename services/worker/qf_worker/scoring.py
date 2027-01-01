"""Idempotent scoring of one envelope.

Shared by the direct dispatcher (core profile, no Kafka) and the Kafka scorer. The envelope
is verified against committed records under the envelope's tenant context; any mismatch is
quarantined rather than scored. The prediction insert is idempotent on
(tenant_id, processing_run_id, event_id, model_version), so redelivery converges.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, text

from qf_contracts import ContractError, validate
from qf_core.artifacts import ArtifactIntegrityError, get_store
from qf_core.db import one, tenant_tx
from qf_core.settings import get_settings
from qf_core.telemetry import DLQ_TOTAL, E2E_LATENCY, MODEL_LOAD, SCORE_LATENCY, SCORED_TOTAL, log
from qf_ml.models import Scorer, load_scorer

from .faults import crash_point

logger = logging.getLogger("qf.scoring")


@dataclass(frozen=True)
class Outcome:
    status: str  # scored | duplicate | quarantined | failed
    failure_type: str | None = None
    detail: str | None = None
    tenant_id: str | None = None
    event_id: str | None = None


class ScoringError(Exception):
    def __init__(self, error_type: str, message: str, fault_injected: bool = False):
        super().__init__(message)
        self.error_type = error_type
        self.fault_injected = fault_injected


_cache: dict[str, tuple[str, Scorer]] = {}
_cache_lock = threading.Lock()


def get_scorer(model_version_id: str, uri: str, sha256: str, algorithm: str) -> Scorer:
    with _cache_lock:
        hit = _cache.get(model_version_id)
        if hit and hit[0] == sha256:
            return hit[1]
    t0 = time.perf_counter()
    try:
        path = get_store().fetch(uri, sha256)
        scorer = load_scorer(path, algorithm)
    except (ArtifactIntegrityError, OSError, ValueError, TypeError) as exc:
        raise ScoringError("MODEL_UNAVAILABLE", f"artifact verification/load failed: {exc}") from exc
    MODEL_LOAD.observe(time.perf_counter() - t0)
    with _cache_lock:
        _cache[model_version_id] = (sha256, scorer)
    return scorer


def clear_cache() -> None:
    with _cache_lock:
        _cache.clear()


def _fault_hits(event_id: str, rate: float) -> bool:
    if rate <= 0:
        return False
    h = int.from_bytes(hashlib.sha256(f"fault|{event_id}".encode()).digest()[:4], "big") / 2**32
    return h < rate


def record_dlq(
    conn: Any,
    *,
    tenant_id: str | None,
    source: str,
    failure_type: str,
    detail: str,
    event_ref: dict[str, Any],
    correlation_id: str | None,
    attempts: int = 1,
) -> None:
    conn.execute(
        text(
            "INSERT INTO dlq_records (tenant_id, source, failure_type, detail, event_ref, attempts, correlation_id)"
            " VALUES (:t, :s, :f, :d, CAST(:e AS jsonb), :a, :c)"
        ),
        {
            "t": tenant_id,
            "s": source,
            "f": failure_type,
            "d": detail[:2000],
            "e": json.dumps(event_ref),
            "a": attempts,
            "c": correlation_id,
        },
    )
    DLQ_TOTAL.labels(failure_type).inc()


def process_envelope(
    engine: Engine, envelope: Any, *, worker: str, trace_id: str | None = None, source: str = "direct"
) -> Outcome:
    """Score one envelope. Transient database errors propagate to the caller (do not advance offsets)."""
    try:
        validate("scoring_envelope.v1", envelope)
    except ContractError as exc:
        return Outcome("quarantined", "SCHEMA_INVALID", str(exc))

    tenant_id = envelope["tenant_id"]
    event_id = envelope["event_id"]

    with tenant_tx(engine, tenant_id) as conn:
        row = one(
            conn,
            """
            SELECT e.payload_hash, e.features, e.accepted_at, a.id AS assignment_id, a.processing_run_id,
                   a.model_version_id, a.policy_generation, a.cohort, a.status, a.attempts, a.last_error,
                   m.artifact_uri, m.artifact_sha256, m.algorithm, m.threshold, m.is_fixture,
                   f.latency_ms, f.error_rate
            FROM processing_assignments a
            JOIN ingest_events e ON e.tenant_id = a.tenant_id AND e.event_id = a.event_id
            JOIN model_versions m ON m.id = a.model_version_id
            LEFT JOIN demo_faults f ON f.tenant_id = a.tenant_id AND f.model_version_id = a.model_version_id
                 AND f.enabled
            WHERE a.id = :a
            """,
            {"a": envelope["assignment_id"]},
        )
        mismatch = None
        if row is None:
            mismatch = "assignment not found under the envelope tenant"
        elif row["payload_hash"] != envelope["payload_hash"]:
            mismatch = "payload hash differs from the committed event"
        elif (
            str(row["processing_run_id"]) != envelope["processing_run_id"]
            or str(row["model_version_id"]) != envelope["model_version_id"]
            or int(row["policy_generation"]) != int(envelope["policy_generation"])
        ):
            mismatch = "envelope run/model/generation differs from the committed assignment"
        if mismatch:
            log(logger, logging.WARNING, "envelope quarantined", event_id=event_id, reason=mismatch)
            return Outcome("quarantined", "ENVELOPE_MISMATCH", mismatch, None, event_id)
        assert row is not None
        if row["status"] == "processed":
            SCORED_TOTAL.labels("duplicate", row["cohort"]).inc()
            return Outcome("duplicate", tenant_id=tenant_id, event_id=event_id)
        if row["status"] == "failed":
            return Outcome("failed", "PREVIOUSLY_FAILED", row["last_error"] or "", tenant_id, event_id)

    s = get_settings()
    last_err: ScoringError | None = None
    for attempt in range(1, s.scoring_max_attempts + 1):
        try:
            t0 = time.perf_counter()
            scorer = get_scorer(
                str(row["model_version_id"]), row["artifact_uri"], row["artifact_sha256"], row["algorithm"]
            )
            fault = False
            if s.demo_faults_enabled and row["latency_ms"]:
                time.sleep(min(int(row["latency_ms"]), 2000) / 1000)
                fault = True
            if s.demo_faults_enabled and row["error_rate"] and _fault_hits(event_id, float(row["error_rate"])):
                raise ScoringError("DEMO_FAULT", "injected demo scoring error", fault_injected=True)
            score = float(scorer.predict_proba([row["features"]])[0])
            score_ms = (time.perf_counter() - t0) * 1000
            break
        except ScoringError as exc:
            last_err = exc
            with tenant_tx(engine, tenant_id) as conn:
                conn.execute(
                    text(
                        "INSERT INTO scoring_errors (tenant_id, event_id, assignment_id, model_version_id, error_type,"
                        " message, fault_injected) VALUES (:t, :e, :a, :m, :ty, :msg, :f)"
                    ),
                    {
                        "t": tenant_id,
                        "e": event_id,
                        "a": row["assignment_id"],
                        "m": row["model_version_id"],
                        "ty": exc.error_type,
                        "msg": str(exc)[:500],
                        "f": exc.fault_injected,
                    },
                )
                conn.execute(
                    text("UPDATE processing_assignments SET attempts = attempts + 1, last_error = :e WHERE id = :a"),
                    {"a": row["assignment_id"], "e": f"{exc.error_type}: {exc}"[:500]},
                )
            if attempt < s.scoring_max_attempts:
                time.sleep(min(0.05 * 2**attempt, 1.0))
    else:
        assert last_err is not None
        with tenant_tx(engine, tenant_id) as conn:
            conn.execute(
                text("UPDATE processing_assignments SET status = 'failed' WHERE id = :a AND status = 'queued'"),
                {"a": row["assignment_id"]},
            )
            record_dlq(
                conn,
                tenant_id=tenant_id,
                source=source,
                failure_type=last_err.error_type,
                detail=str(last_err),
                event_ref={
                    "event_id": event_id,
                    "assignment_id": str(row["assignment_id"]),
                    "schema_version": 1,
                    "model_version_id": str(row["model_version_id"]),
                },
                correlation_id=trace_id,
                attempts=s.scoring_max_attempts,
            )
        SCORED_TOTAL.labels("failed", row["cohort"]).inc()
        log(logger, logging.ERROR, "scoring failed after retries", event_id=event_id, error=last_err.error_type)
        return Outcome("failed", last_err.error_type, str(last_err), tenant_id, event_id)

    threshold = float(row["threshold"])
    crash_point("scorer_before_result_commit")
    with tenant_tx(engine, tenant_id) as conn:
        ins = one(
            conn,
            """
            INSERT INTO predictions (tenant_id, processing_run_id, event_id, model_version_id, assignment_id,
                policy_generation, cohort, score, threshold, predicted_label, is_fixture, fault_injected, accepted_at,
                score_latency_ms, e2e_latency_ms, worker, trace_id)
            VALUES (:t, :r, :e, :m, :a, :g, :c, :s, :th, :pl, :fx, :fi, :acc, :sl,
                    EXTRACT(EPOCH FROM (clock_timestamp() - CAST(:acc AS timestamptz))) * 1000, :w, :tr)
            ON CONFLICT (tenant_id, processing_run_id, event_id, model_version_id) DO NOTHING
            RETURNING e2e_latency_ms
            """,
            {
                "t": tenant_id,
                "r": row["processing_run_id"],
                "e": event_id,
                "m": row["model_version_id"],
                "a": row["assignment_id"],
                "g": row["policy_generation"],
                "c": row["cohort"],
                "s": score,
                "th": threshold,
                "pl": int(score >= threshold),
                "fx": row["is_fixture"],
                "fi": fault,
                "acc": row["accepted_at"],
                "sl": score_ms,
                "w": worker,
                "tr": trace_id,
            },
        )
        conn.execute(
            text(
                "UPDATE processing_assignments SET status = 'processed', processed_at = clock_timestamp()"
                " WHERE id = :a AND status <> 'processed'"
            ),
            {"a": row["assignment_id"]},
        )
    if ins is None:
        SCORED_TOTAL.labels("duplicate", row["cohort"]).inc()
        return Outcome("duplicate", tenant_id=tenant_id, event_id=event_id)
    SCORED_TOTAL.labels("scored", row["cohort"]).inc()
    SCORE_LATENCY.labels(row["cohort"]).observe(score_ms / 1000)
    E2E_LATENCY.labels(row["cohort"]).observe(float(ins["e2e_latency_ms"]) / 1000)
    return Outcome("scored", tenant_id=tenant_id, event_id=event_id)
