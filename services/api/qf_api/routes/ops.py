from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Engine

from qf_core.auth import Principal
from qf_core.db import all_rows, one, tenant_tx
from qf_core.ingest import backlog_state
from qf_core.settings import get_settings

from ..deps import engine, jsonable, principal

router = APIRouter(tags=["operations"])


@router.get("/ops/overview", summary="Ingestion, scoring, label, release and backlog health for the dashboard")
def overview(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    s = get_settings()
    with tenant_tx(eng, p.tenant_id) as conn:
        backlog = backlog_state(conn)
        receipts = all_rows(
            conn,
            """SELECT a.status, count(*) AS n FROM processing_assignments a
                                     JOIN processing_runs r ON r.id = a.processing_run_id AND r.kind = 'canonical'
                                     GROUP BY a.status""",
        )
        totals = one(conn, "SELECT count(*) AS events, max(accepted_at) AS last_accepted FROM ingest_events")
        scoring = all_rows(
            conn,
            """
            SELECT m.id AS model_version_id, m.name || '\\:v' || m.version AS label, m.is_fixture, p.cohort,
                   count(*) AS predictions, avg(p.e2e_latency_ms) AS avg_e2e_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY p.e2e_latency_ms) AS p95_e2e_ms,
                   percentile_cont(0.95) WITHIN GROUP (ORDER BY p.score_latency_ms) AS p95_score_ms,
                   sum(CASE WHEN p.fault_injected THEN 1 ELSE 0 END) AS fault_injected
            FROM predictions p JOIN model_versions m ON m.id = p.model_version_id
            WHERE p.scored_at > now() - interval '5 minutes'
            GROUP BY m.id, m.name, m.version, m.is_fixture, p.cohort""",
        )
        errors = all_rows(
            conn,
            """SELECT model_version_id, error_type, fault_injected, count(*) AS n FROM scoring_errors
                                   WHERE created_at > now() - interval '5 minutes'
                                   GROUP BY model_version_id, error_type, fault_injected""",
        )
        labels = one(
            conn,
            """SELECT count(*) AS predictions, count(l.event_id) AS labeled,
                                     avg(EXTRACT(EPOCH FROM (l.available_at - p.scored_at))) AS avg_label_delay_s,
                                     sum(CASE WHEN l.label IS NOT NULL AND l.label = p.predicted_label
                                         THEN 1 ELSE 0 END)
                                       AS agree
                              FROM predictions p
                              JOIN processing_runs r ON r.id = p.processing_run_id AND r.kind = 'canonical'
                              LEFT JOIN labels l ON l.tenant_id = p.tenant_id AND l.event_id = p.event_id
                                   AND l.label_version = 1 AND l.available_at <= now()""",
        )
        dlq = one(conn, "SELECT count(*) AS n FROM dlq_records")
        jobs = all_rows(conn, "SELECT kind, status, count(*) AS n FROM jobs GROUP BY kind, status")
        incidents = one(conn, "SELECT count(*) AS n FROM incidents WHERE status = 'open'")
        policy = one(
            conn,
            "SELECT p.generation, p.snapshot, p.activated_at FROM release_heads h"
            " JOIN release_policies p ON p.id = h.policy_id",
        )
        faults = all_rows(conn, "SELECT model_version_id, latency_ms, error_rate FROM demo_faults WHERE enabled")
        budget = one(
            conn, "SELECT period, limit_usd, reserved_usd, spent_usd FROM llm_budgets ORDER BY period DESC LIMIT 1"
        )
    preds = int(labels["predictions"]) if labels else 0
    labeled = int(labels["labeled"]) if labels else 0
    alerts: list[dict[str, Any]] = []
    if backlog["level"] != "ok":
        alerts.append(
            {
                "severity": "critical" if backlog["level"] == "stopped" else "warning",
                "code": "BACKLOG",
                "message": f"{backlog['pending']} undelivered events, oldest {backlog['oldest_age_s']:.0f} s",
                "runbook": "RB-01",
            }
        )
    failed = {r["status"]: int(r["n"]) for r in receipts}.get("failed", 0)
    if failed:
        alerts.append(
            {
                "severity": "warning",
                "code": "INTERVENTION_REQUIRED",
                "message": f"{failed} accepted events failed scoring and are in the DLQ",
                "runbook": "RB-02",
            }
        )
    if faults:
        alerts.append(
            {
                "severity": "info",
                "code": "DEMO_FAULT_ACTIVE",
                "message": "A labeled demo fault is injected",
                "runbook": None,
            }
        )
    return jsonable(
        {
            "simulated_data": True,
            "delivery_mode": s.delivery_mode,
            "backlog": backlog,
            "receipts": {r["status"]: int(r["n"]) for r in receipts},
            "events_total": totals["events"] if totals else 0,
            "last_accepted_at": totals["last_accepted"] if totals else None,
            "scoring_5m": scoring,
            "errors_5m": errors,
            "labels": {
                "predictions": preds,
                "labeled": labeled,
                "coverage": (labeled / preds) if preds else None,
                "avg_label_delay_s": labels["avg_label_delay_s"] if labels else None,
                "agreement_on_labeled": (int(labels["agree"]) / labeled) if labels and labeled else None,
                "note": "Quality is computed only from labels that have arrived; with low coverage no quality "
                "verdict is shown.",
            },
            "dlq_records": dlq["n"] if dlq else 0,
            "jobs": jobs,
            "open_incidents": incidents["n"] if incidents else 0,
            "policy": policy,
            "demo_faults": faults,
            "assistant": {"paid_llm_enabled": s.paid_llm_enabled, "budget": budget},
            "alerts": alerts,
        }
    )


@router.get("/ops/dlq")
def dlq(
    limit: int = Query(50, ge=1, le=200), p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            "SELECT id, source, failure_type, detail, event_ref, attempts, correlation_id, created_at"
            " FROM dlq_records ORDER BY created_at DESC LIMIT :l",
            {"l": limit},
        )
    return {"items": jsonable(rows)}


@router.get("/jobs/{job_id}")
def job(job_id: str, p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    import uuid as _uuid

    from qf_core.errors import QFError

    try:
        jid = _uuid.UUID(job_id)
    except ValueError as exc:
        raise QFError("INVALID_INPUT", "job_id must be a UUID") from exc
    with tenant_tx(eng, p.tenant_id) as conn:
        row = one(
            conn,
            "SELECT id, kind, status, payload, result, error, progress, attempts, max_attempts,"
            " lease_generation, created_at, updated_at, finished_at FROM jobs WHERE id = :id",
            {"id": jid},
        )
    if row is None:
        raise QFError("NOT_FOUND", "job not found")
    return jsonable(row)
