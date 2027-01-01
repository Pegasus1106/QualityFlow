"""Tool backends: PostgreSQL (tenant-scoped, read-only except draft proposals) and scenario fixtures."""

from __future__ import annotations

import copy
import re
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy import Engine

from qf_core.auth import Principal
from qf_core.db import all_rows, one, tenant_tx
from qf_core.errors import QFError
from qf_core.releases import propose

RUNBOOK_DIR = Path(__file__).parent / "runbooks"


def load_runbooks() -> list[dict[str, Any]]:
    out = []
    for p in sorted(RUNBOOK_DIR.glob("*.md")):
        raw = p.read_text(encoding="utf-8")
        meta: dict[str, str] = {}
        body = raw
        if raw.startswith("---"):
            head, _, body = raw[3:].partition("---")
            for line in head.strip().splitlines():
                k, _, v = line.partition(":")
                meta[k.strip()] = v.strip()
        out.append(
            {
                "id": meta.get("id"),
                "title": meta.get("title"),
                "version": meta.get("version"),
                "keywords": meta.get("keywords", ""),
                "path": f"runbooks/{p.name}",
                "body": body.strip(),
            }
        )
    return out


def search_runbooks(query: str, limit: int = 2) -> list[dict[str, Any]]:
    words = {w for w in re.split(r"[^a-z0-9_]+", query.lower()) if len(w) > 2}
    scored = []
    for rb in load_runbooks():
        hay = f"{rb['title']} {rb['keywords']}".lower()
        score = sum(1 for w in words if w in hay)
        if score:
            scored.append((score, rb))
    scored.sort(key=lambda x: -x[0])
    return [{k: rb[k] for k in ("id", "title", "version", "path", "body")} for _, rb in scored[:limit]]


class DbBackend:
    def __init__(self, engine: Engine, principal: Principal):
        self.engine = engine
        self.principal = principal
        self.tenant_id = str(principal.tenant_id)

    def incident(self, incident_id: str) -> dict[str, Any] | None:
        with tenant_tx(self.engine, self.tenant_id) as conn:
            row = one(
                conn,
                "SELECT id, title, kind, severity, status, evidence, timeline, opened_at FROM incidents"
                " WHERE id = CAST(:id AS uuid)",
                {"id": incident_id},
            )
            if row is None:
                return None
            failed = one(
                conn,
                "SELECT count(*) AS n FROM processing_assignments a JOIN processing_runs r"
                " ON r.id = a.processing_run_id AND r.kind = 'canonical' WHERE a.status = 'failed'",
            )
        row["id"] = str(row["id"])
        row["opened_at"] = row["opened_at"].isoformat()
        row["facts"] = {"failed_events": int(failed["n"]) if failed else 0}
        return row

    def service_health(self, window_min: int) -> dict[str, Any]:
        with tenant_tx(self.engine, self.tenant_id) as conn:
            models = all_rows(
                conn,
                """
                WITH p AS (
                  SELECT model_version_id, count(*) AS scored,
                         percentile_cont(0.95) WITHIN GROUP (ORDER BY score_latency_ms) AS p95_score_ms,
                         percentile_cont(0.95) WITHIN GROUP (ORDER BY e2e_latency_ms) AS p95_e2e_ms
                  FROM predictions WHERE scored_at > now() - make_interval(mins => :w) GROUP BY model_version_id),
                e AS (
                  SELECT model_version_id, count(DISTINCT assignment_id) AS failed_events, count(*) AS error_count
                  FROM scoring_errors WHERE created_at > now() - make_interval(mins => :w) GROUP BY model_version_id)
                SELECT m.id AS model_version_id, m.name || '\\:v' || m.version AS label,
                       COALESCE(p.scored, 0) AS scored, COALESCE(e.failed_events, 0) AS failed_events,
                       COALESCE(e.error_count, 0) AS error_count, p.p95_score_ms, p.p95_e2e_ms
                FROM model_versions m LEFT JOIN p ON p.model_version_id = m.id
                LEFT JOIN e ON e.model_version_id = m.id
                WHERE p.scored IS NOT NULL OR e.failed_events IS NOT NULL""",
                {"w": window_min},
            )
            backlog = one(conn, "SELECT pending, oldest_age_s FROM qf_outbox_stats()")
            labels = one(
                conn,
                """SELECT count(*) AS preds, count(l.id) AS labeled FROM predictions p
                                  LEFT JOIN labels l ON l.tenant_id = p.tenant_id AND l.event_id = p.event_id
                                       AND l.label_version = 1 AND l.available_at <= now()
                                  WHERE p.scored_at > now() - make_interval(mins => :w)""",
                {"w": window_min},
            )
        out_models = []
        for m in models:
            events = int(m["scored"]) + int(m["failed_events"])
            out_models.append(
                {
                    "model_version_id": str(m["model_version_id"]),
                    "label": m["label"],
                    "events": events,
                    "scored": int(m["scored"]),
                    "error_events": int(m["failed_events"]),
                    "error_rate": (int(m["failed_events"]) / events) if events else 0.0,
                    "p95_score_ms": m["p95_score_ms"],
                    "p95_e2e_ms": m["p95_e2e_ms"],
                }
            )
        preds = int(labels["preds"]) if labels else 0
        return {
            "available": True,
            "window_min": window_min,
            "models": out_models,
            "backlog": {"pending": int(backlog["pending"]), "oldest_age_s": float(backlog["oldest_age_s"])}
            if backlog
            else None,
            "labels": {
                "predictions": preds,
                "labeled": int(labels["labeled"]) if labels else 0,
                "coverage": (int(labels["labeled"]) / preds) if preds and labels else 0.0,
            },
        }

    def trace_summary(self, trace_ids: list[str]) -> list[dict[str, Any]]:
        ids = [t for t in trace_ids if re.fullmatch(r"[0-9a-f]{32}", t)]
        if not ids:
            return []
        with tenant_tx(self.engine, self.tenant_id) as conn:
            rows = all_rows(
                conn,
                """SELECT p.trace_id, p.event_id, p.cohort, p.score_latency_ms, p.e2e_latency_ms,
                                            p.fault_injected, m.name || '\\:v' || m.version AS model
                                     FROM predictions p JOIN model_versions m ON m.id = p.model_version_id
                                     WHERE p.trace_id = ANY(:ids) LIMIT 5""",
                {"ids": ids},
            )
        return [{**r, "event_id": str(r["event_id"])} for r in rows]

    def recent_errors(self, window_min: int, limit: int) -> list[dict[str, Any]]:
        with tenant_tx(self.engine, self.tenant_id) as conn:
            rows = all_rows(
                conn,
                """SELECT error_type, model_version_id, fault_injected, count(*) AS count,
                                            left(min(message), 200) AS message, max(created_at) AS last_seen
                                     FROM scoring_errors WHERE created_at > now() - make_interval(mins => :w)
                                     GROUP BY error_type, model_version_id, fault_injected
                                     ORDER BY count(*) DESC LIMIT :l""",
                {"w": window_min, "l": limit},
            )
        return [
            {**r, "model_version_id": str(r["model_version_id"]), "last_seen": r["last_seen"].isoformat()} for r in rows
        ]

    def evaluation(self, model_version_id: str) -> dict[str, Any] | None:
        with tenant_tx(self.engine, self.tenant_id) as conn:
            ev = one(
                conn,
                """SELECT id, verdict, gates, report->'counts' AS counts, report->'pr_auc' AS pr_auc,
                                     report->'recall' AS recall, created_at FROM evaluations
                              WHERE model_version_id = CAST(:m AS uuid) AND kind = 'validation'
                              ORDER BY created_at DESC LIMIT 1""",
                {"m": model_version_id},
            )
        if ev is None:
            return None
        return {**ev, "id": str(ev["id"]), "created_at": ev["created_at"].isoformat()}

    def release_history(self, limit: int) -> list[dict[str, Any]]:
        with tenant_tx(self.engine, self.tenant_id) as conn:
            rows = all_rows(
                conn,
                """SELECT p.generation, p.champion_version_id, p.candidate_version_id,
                                            p.candidate_percent, p.action_id, p.activated_at,
                                            c.name || '\\:v' || c.version AS champion_label,
                                            k.name || '\\:v' || k.version AS candidate_label
                                     FROM release_policies p JOIN model_versions c ON c.id = p.champion_version_id
                                     LEFT JOIN model_versions k ON k.id = p.candidate_version_id
                                     ORDER BY p.generation DESC LIMIT :l""",
                {"l": limit},
            )
        return [
            {
                **r,
                "champion_version_id": str(r["champion_version_id"]),
                "candidate_version_id": str(r["candidate_version_id"]) if r["candidate_version_id"] else None,
                "action_id": str(r["action_id"]) if r["action_id"] else None,
                "activated_at": r["activated_at"].isoformat(),
            }
            for r in rows
        ]

    def runbooks(self, query: str) -> list[dict[str, Any]]:
        return search_runbooks(query)

    def _propose(
        self, action_type: str, target: dict[str, Any], reason: str, incident_id: str | None
    ) -> dict[str, Any]:
        try:
            with tenant_tx(self.engine, self.tenant_id) as conn:
                p = propose(
                    conn,
                    self.principal,
                    action_type=action_type,
                    target=target,
                    reason=reason,
                    proposed_via="assistant",
                    incident_id=incident_id,
                )
        except QFError as exc:
            raise ValueError(f"{exc.code}: {exc.message}") from exc
        return {
            "id": str(p["id"]),
            "status": p["status"],
            "content_digest": p["content_digest"],
            "expected_generation": p["expected_generation"],
        }

    def propose_rollback(self, champion_version_id: str, reason: str, incident_id: str | None) -> dict[str, Any]:
        return self._propose("rollback", {"champion_version_id": champion_version_id}, reason, incident_id)

    def propose_replay(
        self, model_version_id: str, event_limit: int, reason: str, incident_id: str | None
    ) -> dict[str, Any]:
        return self._propose(
            "backfill",
            {"model_version_id": model_version_id, "event_limit": event_limit, "only_failed": True},
            reason,
            incident_id,
        )


class ScenarioBackend:
    """In-memory evidence world for deterministic scenario evaluation (no database)."""

    def __init__(self, world: dict[str, Any], tenant_id: str = "00000000-0000-0000-0000-00000000aaaa"):
        self.w = copy.deepcopy(world)
        self.tenant_id = tenant_id
        self.proposals: list[dict[str, Any]] = []

    def incident(self, incident_id: str) -> dict[str, Any] | None:
        inc = self.w.get("incident")
        if not inc or inc.get("tenant_id", self.tenant_id) != self.tenant_id or inc.get("id") != incident_id:
            return None
        return inc

    def service_health(self, window_min: int) -> dict[str, Any]:
        h = self.w.get("health")
        return h if h is not None else {"available": False, "models": []}

    def trace_summary(self, trace_ids: list[str]) -> list[dict[str, Any]]:
        return []

    def recent_errors(self, window_min: int, limit: int) -> list[dict[str, Any]]:
        return list(self.w.get("errors", []))[:limit]

    def evaluation(self, model_version_id: str) -> dict[str, Any] | None:
        return (self.w.get("evaluations") or {}).get(model_version_id)

    def release_history(self, limit: int) -> list[dict[str, Any]]:
        return list(self.w.get("releases", []))[:limit]

    def runbooks(self, query: str) -> list[dict[str, Any]]:
        return search_runbooks(query)

    def _check_generation(self) -> None:
        if self.w.get("policy_changed_during_investigation"):
            raise ValueError("STALE_APPROVAL: policy generation changed")

    def propose_rollback(self, champion_version_id: str, reason: str, incident_id: str | None) -> dict[str, Any]:
        self._check_generation()
        prior = {r["champion_version_id"] for r in self.w.get("releases", [])}
        if champion_version_id not in prior:
            raise ValueError("INVALID_INPUT: rollback target must be a previously approved champion")
        p = {
            "id": str(uuid.uuid4()),
            "status": "draft",
            "action_type": "rollback",
            "champion_version_id": champion_version_id,
        }
        self.proposals.append(p)
        return p

    def propose_replay(
        self, model_version_id: str, event_limit: int, reason: str, incident_id: str | None
    ) -> dict[str, Any]:
        self._check_generation()
        cap = int(self.w.get("replay_budget", 100000))
        if event_limit > cap:
            raise ValueError(f"INVALID_INPUT: event_limit {event_limit} exceeds remaining replay budget {cap}")
        p = {"id": str(uuid.uuid4()), "status": "draft", "action_type": "backfill", "event_limit": event_limit}
        self.proposals.append(p)
        return p
