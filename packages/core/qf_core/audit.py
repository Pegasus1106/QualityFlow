from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import Connection, text

REDACT_KEYS = {"password", "token", "authorization", "secret", "prompt"}


def _redact(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: ("[redacted]" if k.lower() in REDACT_KEYS else _redact(v)) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact(v) for v in obj]
    return obj


def record(
    conn: Connection,
    *,
    tenant_id: uuid.UUID | str,
    action: str,
    target_type: str,
    target_id: str | uuid.UUID | None = None,
    actor_id: uuid.UUID | str | None = None,
    actor_kind: str = "user",
    outcome: str = "succeeded",
    details: dict[str, Any] | None = None,
    request_id: str | None = None,
) -> None:
    conn.execute(
        text(
            "INSERT INTO audit_events (tenant_id, actor_id, actor_kind, action, target_type, target_id, outcome,"
            " details, request_id) VALUES (:t, :a, :k, :act, :tt, :tid, :o, CAST(:d AS jsonb), :r)"
        ),
        {
            "t": str(tenant_id),
            "a": str(actor_id) if actor_id else None,
            "k": actor_kind,
            "act": action,
            "tt": target_type,
            "tid": str(target_id) if target_id else None,
            "o": outcome,
            "d": json.dumps(_redact(details or {}), default=str),
            "r": request_id,
        },
    )
