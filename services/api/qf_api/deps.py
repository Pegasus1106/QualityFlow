from __future__ import annotations

import base64
import json
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import jwt
from fastapi import Depends, Header, Request
from fastapi.responses import JSONResponse
from sqlalchemy import Connection, Engine, text

from qf_core.auth import Principal, decode_token
from qf_core.canonical import content_digest
from qf_core.db import get_engine, one, system_tx
from qf_core.errors import QFError


def engine() -> Engine:
    return get_engine()


def request_id(request: Request) -> str:
    return str(getattr(request.state, "request_id", "unknown"))


def principal(authorization: str | None = Header(default=None), eng: Engine = Depends(engine)) -> Principal:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise QFError("UNAUTHENTICATED", "Bearer token required")
    try:
        claims = decode_token(authorization.split(" ", 1)[1].strip())
        uid, tid = uuid.UUID(claims["sub"]), uuid.UUID(claims["tid"])
    except (jwt.PyJWTError, ValueError, KeyError) as exc:
        raise QFError("UNAUTHENTICATED", "Invalid or expired session") from exc
    # Role and tenant membership are re-read on every request; the token never carries privileges.
    with system_tx(eng) as conn:
        row = one(
            conn,
            """SELECT u.username, m.role, t.slug FROM users u
                           JOIN memberships m ON m.user_id = u.id JOIN tenants t ON t.id = m.tenant_id
                           WHERE u.id = :u AND m.tenant_id = :t""",
            {"u": uid, "t": tid},
        )
    if row is None:
        raise QFError("UNAUTHENTICATED", "Session no longer matches a tenant membership")
    return Principal(user_id=uid, username=row["username"], tenant_id=tid, tenant_slug=row["slug"], role=row["role"])


def require(role: str) -> Callable[[Principal], Principal]:
    def dep(p: Principal = Depends(principal)) -> Principal:
        if not p.has(role):
            raise QFError("FORBIDDEN", f"This operation requires the {role} role; you are {p.role}.")
        return p

    return dep


def idempotency_key(key: str | None = Header(default=None, alias="Idempotency-Key")) -> str:
    if not key or not 8 <= len(key) <= 128:
        raise QFError("INVALID_INPUT", "An Idempotency-Key header (8-128 characters) is required for this operation")
    return key


def idempotent(
    conn: Connection, p: Principal, route: str, key: str, body: Any, fn: Callable[[], tuple[int, dict[str, Any]]]
) -> JSONResponse:
    """Persisted idempotency: same key + same request returns the stored response; different request is 409."""
    req_hash = content_digest({"route": route, "body": body})
    prior = one(
        conn,
        "SELECT request_hash, response_status, response_body, actor_id FROM idempotency_keys"
        " WHERE tenant_id = :t AND route = :r AND key = :k AND expires_at > now()",
        {"t": p.tenant_id, "r": route, "k": key},
    )
    if prior is not None:
        if prior["request_hash"] != req_hash or prior["actor_id"] != p.user_id:
            raise QFError("IDEMPOTENCY_CONFLICT", "This Idempotency-Key was used with a different request")
        return JSONResponse(
            prior["response_body"], status_code=prior["response_status"], headers={"Idempotent-Replay": "true"}
        )
    status, resp = fn()
    conn.execute(
        text(
            "INSERT INTO idempotency_keys (tenant_id, route, key, actor_id, request_hash, response_status,"
            " response_body, expires_at) VALUES (:t, :r, :k, :a, :h, :s, CAST(:b AS jsonb), :x)"
            " ON CONFLICT (tenant_id, route, key) DO UPDATE SET request_hash = EXCLUDED.request_hash,"
            " response_status = EXCLUDED.response_status, response_body = EXCLUDED.response_body,"
            " actor_id = EXCLUDED.actor_id, created_at = now(), expires_at = EXCLUDED.expires_at"
            " WHERE idempotency_keys.expires_at <= now()"
        ),
        {
            "t": p.tenant_id,
            "r": route,
            "k": key,
            "a": p.user_id,
            "h": req_hash,
            "s": status,
            "b": json.dumps(resp, default=str),
            "x": datetime.now(UTC) + timedelta(hours=24),
        },
    )
    return JSONResponse(json.loads(json.dumps(resp, default=str)), status_code=status)


def encode_cursor(ts: datetime, row_id: Any) -> str:
    return base64.urlsafe_b64encode(f"{ts.isoformat()}|{row_id}".encode()).decode()


def decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    try:
        ts, rid = base64.urlsafe_b64decode(cursor.encode()).decode().split("|", 1)
        return datetime.fromisoformat(ts), rid
    except (ValueError, UnicodeDecodeError) as exc:
        raise QFError("INVALID_INPUT", "invalid pagination cursor") from exc


def jsonable(obj: Any) -> Any:
    return json.loads(json.dumps(obj, default=str))
