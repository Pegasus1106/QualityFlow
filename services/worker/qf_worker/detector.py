"""Periodic operational-regression detector. Opens deduplicated incidents with evidence snapshots.

Operational signals (errors, latency) are evaluated immediately. Labeled quality is not used here:
labels arrive late and coverage is reported separately.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Connection, Engine

from qf_core import audit
from qf_core.db import all_rows, one, system_tx, tenant_tx
from qf_core.telemetry import INCIDENTS_OPENED, log

logger = logging.getLogger("qf.detector")
MIN_EVENTS = 20
ERROR_RATE = 0.01
LATENCY_FLOOR_MS = 500.0


def _open(conn: Connection, tenant: str, kind: str, key: str, title: str, severity: str, evidence: Any) -> bool:
    row = one(
        conn,
        """INSERT INTO incidents (tenant_id, title, kind, severity, dedupe_key, evidence, timeline)
                       VALUES (:t, :ti, :k, :s, :d, CAST(:e AS jsonb), CAST(:tl AS jsonb))
                       ON CONFLICT (tenant_id, dedupe_key) WHERE status = 'open' DO NOTHING RETURNING id""",
        {
            "t": tenant,
            "ti": title,
            "k": kind,
            "s": severity,
            "d": key,
            "e": json.dumps(evidence, default=str),
            "tl": json.dumps([{"at": datetime.now(UTC).isoformat(), "event": "opened by detector"}]),
        },
    )
    if row:
        INCIDENTS_OPENED.labels(kind).inc()
        audit.record(
            conn,
            tenant_id=tenant,
            actor_kind="system",
            action="incident.opened",
            target_type="incident",
            target_id=row["id"],
            details={"kind": kind, "dedupe_key": key},
        )
        log(logger, logging.WARNING, "incident opened", kind=kind, tenant_id=tenant)
    return row is not None


def model_stats(conn: Connection, window_min: int = 5) -> dict[str, dict[str, Any]]:
    rows = all_rows(
        conn,
        """
        WITH p AS (SELECT model_version_id, count(*) AS n,
                          percentile_cont(0.95) WITHIN GROUP (ORDER BY score_latency_ms) AS p95
                   FROM predictions WHERE scored_at > now() - make_interval(mins => :w) GROUP BY model_version_id),
             e AS (SELECT model_version_id, count(DISTINCT assignment_id) AS f FROM scoring_errors
                   WHERE created_at > now() - make_interval(mins => :w) GROUP BY model_version_id)
        SELECT COALESCE(p.model_version_id, e.model_version_id) AS m, COALESCE(p.n, 0) AS n,
               COALESCE(e.f, 0) AS f, p.p95
        FROM p FULL OUTER JOIN e ON e.model_version_id = p.model_version_id""",
        {"w": window_min},
    )
    out = {}
    for r in rows:
        events = int(r["n"]) + int(r["f"])
        out[str(r["m"])] = {
            "events": events,
            "error_events": int(r["f"]),
            "error_rate": int(r["f"]) / events if events else 0.0,
            "p95_score_ms": r["p95"],
        }
    return out


def scan_tenant(conn: Connection, tenant: str) -> list[str]:
    opened = []
    pol = one(conn, "SELECT p.* FROM release_heads h JOIN release_policies p ON p.id = h.policy_id")
    if pol and pol["candidate_version_id"]:
        stats = model_stats(conn)
        cand = stats.get(str(pol["candidate_version_id"]))
        champ = stats.get(str(pol["champion_version_id"]), {"error_rate": 0.0, "p95_score_ms": 0.0})
        if cand and cand["events"] >= MIN_EVENTS:
            signals = []
            if cand["error_rate"] > max(ERROR_RATE, 3 * champ["error_rate"]):
                signals.append("error_rate")
            if (cand["p95_score_ms"] or 0) > max(LATENCY_FLOOR_MS, 3 * (champ["p95_score_ms"] or 0)):
                signals.append("latency")
            if signals:
                ev = {
                    "generation": pol["generation"],
                    "candidate": cand,
                    "champion": champ,
                    "signals": signals,
                    "collected_at": datetime.now(UTC).isoformat(),
                    "window_min": 5,
                }
                if _open(
                    conn,
                    tenant,
                    "candidate_regression",
                    f"candidate-regression:{pol['generation']}:{pol['candidate_version_id']}",
                    f"Candidate regression ({', '.join(signals)}) in generation {pol['generation']}",
                    "critical" if "error_rate" in signals else "warning",
                    [ev],
                ):
                    opened.append("candidate_regression")
    failed = one(
        conn,
        """SELECT count(*) AS n FROM processing_assignments a JOIN processing_runs r
                          ON r.id = a.processing_run_id AND r.kind = 'canonical' WHERE a.status = 'failed'""",
    )
    if failed and int(failed["n"]) > 0:
        if _open(
            conn,
            tenant,
            "scoring_failures",
            "scoring-failures",
            f"{failed['n']} accepted events need intervention (scoring failed)",
            "warning",
            [{"failed_events": int(failed["n"]), "collected_at": datetime.now(UTC).isoformat()}],
        ):
            opened.append("scoring_failures")
    backlog = one(conn, "SELECT pending, oldest_age_s FROM qf_outbox_stats()")
    mine = one(conn, "SELECT count(*) AS n FROM outbox WHERE published_at IS NULL")
    if backlog and float(backlog["oldest_age_s"]) > 120 and mine and int(mine["n"]) > 0:
        if _open(
            conn,
            tenant,
            "backlog",
            "backlog",
            "Outbox backlog: oldest undelivered event above 120 s",
            "warning",
            [{**backlog, "tenant_pending": int(mine["n"]), "collected_at": datetime.now(UTC).isoformat()}],
        ):
            opened.append("backlog")
    return opened


def scan(engine: Engine) -> dict[str, list[str]]:
    with system_tx(engine) as conn:
        tenants = [str(r["id"]) for r in all_rows(conn, "SELECT id FROM tenants")]
    out = {}
    for t in tenants:
        with tenant_tx(engine, t) as conn:
            out[t] = scan_tenant(conn, t)
    return out
