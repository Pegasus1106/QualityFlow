from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from qf_core import audit
from qf_core.auth import Principal
from qf_core.db import all_rows, one, tenant_tx
from qf_core.errors import QFError
from qf_core.jobs import enqueue
from qf_core.settings import get_settings

from ..deps import engine, jsonable, principal, request_id, require

router = APIRouter(tags=["incidents"])


class IncidentIn(BaseModel):
    title: str = Field(min_length=3, max_length=200)
    kind: str = Field(default="manual", pattern=r"^[a-z_]{3,40}$")
    severity: str = Field(default="warning", pattern=r"^(info|warning|critical)$")


@router.get("/incidents")
def list_incidents(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            "SELECT id, title, kind, severity, status, opened_at, resolved_at FROM incidents"
            " ORDER BY opened_at DESC LIMIT 50",
        )
    return {"items": jsonable(rows)}


@router.post("/incidents", status_code=201)
def create_incident(
    body: IncidentIn, request: Request, p: Principal = Depends(require("engineer")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        row = one(
            conn,
            """INSERT INTO incidents (tenant_id, title, kind, severity, dedupe_key, timeline)
                           VALUES (:t, :ti, :k, :s, :d, CAST(:tl AS jsonb)) RETURNING id""",
            {
                "t": p.tenant_id,
                "ti": body.title,
                "k": body.kind,
                "s": body.severity,
                "d": f"manual:{uuid.uuid4()}",
                "tl": json.dumps([{"at": "now", "event": "opened manually", "by": p.username}]),
            },
        )
        assert row is not None
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="incident.opened",
            target_type="incident",
            target_id=row["id"],
            request_id=request_id(request),
        )
    return {"id": str(row["id"])}


@router.get("/incidents/{incident_id}")
def get_incident(
    incident_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        inc = one(conn, "SELECT * FROM incidents WHERE id = :id", {"id": incident_id})
        if inc is None:
            raise QFError("NOT_FOUND", "incident not found")
        inv = all_rows(
            conn,
            "SELECT id, provider, is_fixture, status, result, tool_calls, usage, created_at"
            " FROM investigations WHERE incident_id = :id ORDER BY created_at DESC",
            {"id": incident_id},
        )
        props = all_rows(
            conn,
            "SELECT id, action_type, status, content, content_digest, proposed_via, created_at,"
            " expires_at FROM action_proposals WHERE incident_id = :id ORDER BY created_at DESC",
            {"id": incident_id},
        )
    return jsonable({**inc, "investigations": inv, "proposals": props})


@router.post("/incidents/{incident_id}/investigations", status_code=202)
def investigate(
    incident_id: uuid.UUID, request: Request, p: Principal = Depends(require("engineer")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    s = get_settings()
    provider = "bedrock" if s.paid_llm_enabled else "fixture"
    with tenant_tx(eng, p.tenant_id) as conn:
        inc = one(conn, "SELECT id FROM incidents WHERE id = :id", {"id": incident_id})
        if inc is None:
            raise QFError("NOT_FOUND", "incident not found")
        active = one(
            conn,
            "SELECT id FROM investigations WHERE incident_id = :id AND status IN ('queued','running')",
            {"id": incident_id},
        )
        if active:
            return {"investigation_id": str(active["id"]), "status": "queued", "provider": provider}
        inv = one(
            conn,
            """INSERT INTO investigations (tenant_id, incident_id, provider, is_fixture, requested_by)
                           VALUES (:t, :i, :p, :f, :u) RETURNING id""",
            {"t": p.tenant_id, "i": incident_id, "p": provider, "f": provider == "fixture", "u": p.user_id},
        )
        assert inv is not None
        job = enqueue(
            conn,
            tenant_id=p.tenant_id,
            kind="investigate",
            created_by=p.user_id,
            max_attempts=1,
            payload={
                "investigation_id": str(inv["id"]),
                "incident_id": str(incident_id),
                "requested_by": str(p.user_id),
            },
        )
        conn.execute(text("UPDATE investigations SET job_id = :j WHERE id = :i"), {"j": job, "i": inv["id"]})
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="investigation.requested",
            target_type="incident",
            target_id=incident_id,
            request_id=request_id(request),
            details={"provider": provider},
        )
    return {
        "investigation_id": str(inv["id"]),
        "status": "queued",
        "provider": provider,
        "paid_llm_enabled": s.paid_llm_enabled,
    }


@router.get("/investigations/{investigation_id}")
def get_investigation(
    investigation_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        inv = one(conn, "SELECT * FROM investigations WHERE id = :id", {"id": investigation_id})
    if inv is None:
        raise QFError("NOT_FOUND", "investigation not found")
    return jsonable(inv)


@router.post("/incidents/{incident_id}/resolve")
def resolve(
    incident_id: uuid.UUID, request: Request, p: Principal = Depends(require("engineer")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        res = conn.execute(
            text(
                "UPDATE incidents SET status = 'resolved', resolved_at = now(),"
                " timeline = timeline || CAST(:tl AS jsonb) WHERE id = :id AND status <> 'resolved'"
            ),
            {"id": incident_id, "tl": json.dumps([{"event": "resolved", "by": p.username}])},
        )
        if res.rowcount == 0:
            raise QFError("NOT_FOUND", "open incident not found")
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="incident.resolved",
            target_type="incident",
            target_id=incident_id,
            request_id=request_id(request),
        )
    return {"status": "resolved"}
