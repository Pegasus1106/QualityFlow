from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import Engine

from qf_core.auth import Principal
from qf_core.db import all_rows, tenant_tx

from ..deps import engine, jsonable, principal

router = APIRouter(tags=["audit"])


@router.get("/audit-events")
def audit_events(
    limit: int = Query(50, ge=1, le=200),
    before_id: int | None = Query(None, ge=1),
    target_id: str | None = Query(None, max_length=64),
    p: Principal = Depends(principal),
    eng: Engine = Depends(engine),
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            """SELECT a.id, a.actor_id, u.username AS actor, a.actor_kind, a.action, a.target_type,
                                        a.target_id, a.outcome, a.details, a.request_id, a.created_at
                                 FROM audit_events a LEFT JOIN users u ON u.id = a.actor_id
                                 WHERE (CAST(:b AS bigint) IS NULL OR a.id < :b)
                                   AND (CAST(:tid AS text) IS NULL OR a.target_id = :tid)
                                 ORDER BY a.id DESC LIMIT :l""",
            {"b": before_id, "l": limit, "tid": target_id},
        )
    return {
        "items": jsonable(rows),
        "next_before_id": rows[-1]["id"] if len(rows) == limit else None,
        "boundary": "Append-only for application roles; not tamper-proof against a database superuser.",
    }
