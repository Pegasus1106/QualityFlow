from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from qf_core import audit, releases
from qf_core.auth import Principal
from qf_core.db import all_rows, one, tenant_tx
from qf_core.errors import QFError
from qf_core.registry import get_registry
from qf_core.settings import get_settings

from ..deps import engine, idempotency_key, idempotent, jsonable, principal, request_id, require

router = APIRouter(tags=["releases"])


class AliasRef(BaseModel):
    mlflow_model_name: str = Field(max_length=200)
    alias: str = Field(max_length=100)


class ProposalIn(BaseModel):
    action_type: Literal["release_change", "rollback", "backfill"]
    champion_version_id: uuid.UUID | None = None
    candidate_version_id: uuid.UUID | None = None
    candidate_alias: AliasRef | None = None
    candidate_percent: int = Field(default=0, ge=0, le=50)
    gate_exception_reason: str | None = Field(default=None, max_length=1000)
    model_version_id: uuid.UUID | None = None
    event_limit: int | None = Field(default=None, ge=1, le=100000)
    only_failed: bool = False
    reason: str = Field(min_length=3, max_length=2000)
    ttl_minutes: int = Field(default=30, ge=1, le=1440)
    incident_id: uuid.UUID | None = None


def _resolve_alias(conn: Any, ref: AliasRef) -> str:
    """Resolve a mutable alias to an immutable application model version, once, at proposal time."""
    try:
        version = get_registry().resolve_alias(ref.mlflow_model_name, ref.alias)
    except Exception as exc:
        raise QFError("MODEL_UNAVAILABLE", f"Could not resolve alias {ref.alias}: {exc}") from exc
    mv = one(
        conn,
        "SELECT id FROM model_versions WHERE mlflow_model_name = :n AND mlflow_model_version = :v",
        {"n": ref.mlflow_model_name, "v": version},
    )
    if mv is None:
        raise QFError("NOT_FOUND", f"Registry version {version} is not a known application model version")
    return str(mv["id"])


def _proposal_out(conn: Any, p: dict[str, Any]) -> dict[str, Any]:
    appr = all_rows(
        conn,
        "SELECT id, decision, decided_by, comment, content_digest, created_at, expires_at FROM approvals"
        " WHERE proposal_id = :p ORDER BY created_at",
        {"p": p["id"]},
    )
    act = one(
        conn,
        "SELECT id, status, result, executed_by, started_at, finished_at FROM actions WHERE id = :p",
        {"p": p["id"]},
    )
    attempts = all_rows(
        conn,
        "SELECT outcome, reason, actor_id, created_at FROM action_attempts WHERE proposal_id = :p ORDER BY created_at",
        {"p": p["id"]},
    )
    return jsonable({**p, "approvals": appr, "action": act, "attempts": attempts})


@router.post("/release-proposals", status_code=201)
def create_proposal(
    body: ProposalIn,
    request: Request,
    key: str = Depends(idempotency_key),
    p: Principal = Depends(require("engineer")),
    eng: Engine = Depends(engine),
) -> JSONResponse:
    rid = request_id(request)
    with tenant_tx(eng, p.tenant_id) as conn:
        target: dict[str, Any] = {}
        if body.action_type == "release_change":
            cand = str(body.candidate_version_id) if body.candidate_version_id else None
            if body.candidate_alias:
                cand = _resolve_alias(conn, body.candidate_alias)
            target = {
                "champion_version_id": str(body.champion_version_id) if body.champion_version_id else None,
                "candidate_version_id": cand,
                "candidate_percent": body.candidate_percent,
                "gate_exception_reason": body.gate_exception_reason,
            }
        elif body.action_type == "rollback":
            target = {"champion_version_id": str(body.champion_version_id) if body.champion_version_id else None}
        else:
            if not body.model_version_id or not body.event_limit:
                raise QFError("INVALID_INPUT", "backfill requires model_version_id and event_limit")
            target = {
                "model_version_id": str(body.model_version_id),
                "event_limit": body.event_limit,
                "only_failed": body.only_failed,
            }
        req = jsonable(body.model_dump())

        def create() -> tuple[int, dict[str, Any]]:
            row = releases.propose(
                conn,
                p,
                action_type=body.action_type,
                target=target,
                reason=body.reason,
                incident_id=str(body.incident_id) if body.incident_id else None,
                ttl_minutes=body.ttl_minutes,
                request_id=rid,
            )
            return 201, _proposal_out(conn, row)

        return idempotent(conn, p, "POST /release-proposals", key, req, create)


@router.get("/release-proposals")
def list_proposals(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(conn, "SELECT * FROM action_proposals ORDER BY created_at DESC LIMIT 50")
        return {"items": [_proposal_out(conn, r) for r in rows]}


@router.get("/release-proposals/{proposal_id}")
def get_proposal(
    proposal_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        row = one(conn, "SELECT * FROM action_proposals WHERE id = :id", {"id": proposal_id})
        if row is None:
            raise QFError("NOT_FOUND", "proposal not found")
        return _proposal_out(conn, row)


@router.post("/release-proposals/{proposal_id}/submit")
def submit(
    proposal_id: uuid.UUID, request: Request, p: Principal = Depends(require("engineer")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        row = releases.submit_draft(conn, p, str(proposal_id), request_id(request))
        return _proposal_out(conn, row)


class ApprovalIn(BaseModel):
    proposal_id: uuid.UUID
    content_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    decision: Literal["approved", "rejected"]
    comment: str | None = Field(default=None, max_length=1000)


@router.post("/approvals", status_code=201)
def approve(
    body: ApprovalIn, request: Request, p: Principal = Depends(require("admin")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        appr = releases.decide(
            conn,
            p,
            proposal_id=str(body.proposal_id),
            content_digest_=body.content_digest,
            decision=body.decision,
            comment=body.comment,
            request_id=request_id(request),
        )
    return jsonable(appr)


@router.post("/actions/{action_id}/execute")
def execute(
    action_id: uuid.UUID, request: Request, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    # Role is checked inside the executor so that denied attempts are recorded.
    return jsonable(releases.execute_action(eng, p, str(action_id), request_id(request)))


@router.get("/release-policies/current")
def current(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        pol = releases.current_policy(conn, str(p.tenant_id))
    if pol is None:
        raise QFError("NOT_FOUND", "no active release policy")
    return jsonable(pol)


@router.get("/release-policies")
def history(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            """SELECT p.*, (SELECT count(*) FROM processing_assignments a
                                               WHERE a.policy_generation = p.generation) AS assignments
                                 FROM release_policies p ORDER BY generation DESC LIMIT 50""",
        )
    return {"items": jsonable(rows)}


class FaultIn(BaseModel):
    model_version_id: uuid.UUID
    latency_ms: int = Field(default=0, ge=0, le=2000)
    error_rate: float = Field(default=0, ge=0, le=1)


def _demo_guard(p: Principal, conn: Any) -> None:
    s = get_settings()
    if not s.demo_faults_enabled or s.env not in ("local", "demo", "test"):
        raise QFError("FORBIDDEN", "Demo faults are disabled in this environment")
    t = one(conn, "SELECT is_demo FROM tenants WHERE id = :t", {"t": p.tenant_id})
    if not t or not t["is_demo"]:
        raise QFError("FORBIDDEN", "Demo faults are only allowed for a demo tenant")


@router.post("/demo/faults", status_code=201, summary="Inject a labeled demo latency/error fault on one model version")
def set_fault(
    body: FaultIn, request: Request, p: Principal = Depends(require("admin")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        _demo_guard(p, conn)
        conn.execute(
            text("""INSERT INTO demo_faults (tenant_id, model_version_id, latency_ms, error_rate, created_by)
                             VALUES (:t, :m, :l, :e, :u)
                             ON CONFLICT (tenant_id, model_version_id) DO UPDATE SET latency_ms = EXCLUDED.latency_ms,
                               error_rate = EXCLUDED.error_rate, enabled = true, created_at = now()"""),
            {"t": p.tenant_id, "m": body.model_version_id, "l": body.latency_ms, "e": body.error_rate, "u": p.user_id},
        )
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="demo_fault.injected",
            target_type="model_version",
            target_id=body.model_version_id,
            request_id=request_id(request),
            details={"latency_ms": body.latency_ms, "error_rate": body.error_rate, "label": "DEMO FAULT"},
        )
    return {"status": "injected", "label": "DEMO FAULT", **jsonable(body.model_dump())}


@router.delete("/demo/faults/{model_version_id}")
def clear_fault(
    model_version_id: uuid.UUID,
    request: Request,
    p: Principal = Depends(require("admin")),
    eng: Engine = Depends(engine),
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        _demo_guard(p, conn)
        conn.execute(text("DELETE FROM demo_faults WHERE model_version_id = :m"), {"m": model_version_id})
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="demo_fault.cleared",
            target_type="model_version",
            target_id=model_version_id,
            request_id=request_id(request),
        )
    return {"status": "cleared"}


@router.get("/demo/faults")
def list_faults(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(conn, "SELECT * FROM demo_faults WHERE enabled")
    return {"items": jsonable(rows), "label": "DEMO FAULT"}
