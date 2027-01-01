from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from qf_core.auth import Principal, issue_token, verify_password
from qf_core.db import all_rows, one, system_tx
from qf_core.errors import QFError

from ..deps import engine, principal

router = APIRouter(tags=["sessions"])


class SessionIn(BaseModel):
    username: str = Field(min_length=3, max_length=40)
    password: str = Field(min_length=1, max_length=200)
    tenant_slug: str | None = Field(default=None, max_length=40)


@router.post("/sessions", status_code=201)
def create_session(body: SessionIn, request: Request, eng: Engine = Depends(engine)) -> dict[str, object]:
    with system_tx(eng) as conn:
        user = one(
            conn,
            "SELECT id, username, display_name, password_hash FROM users WHERE username = :u",
            {"u": body.username.lower()},
        )
        if user is None or not verify_password(body.password, user["password_hash"]):
            raise QFError("UNAUTHENTICATED", "Unknown user or wrong password")
        tenants = all_rows(
            conn,
            """SELECT t.id, t.slug, t.name, t.is_demo, m.role FROM memberships m
                                    JOIN tenants t ON t.id = m.tenant_id WHERE m.user_id = :u ORDER BY t.slug""",
            {"u": user["id"]},
        )
    if not tenants:
        raise QFError("FORBIDDEN", "User has no tenant membership")
    chosen = tenants[0]
    if body.tenant_slug:
        match = [t for t in tenants if t["slug"] == body.tenant_slug]
        if not match:
            raise QFError("FORBIDDEN", "User is not a member of that tenant")
        chosen = match[0]
    token, exp = issue_token(user["id"], chosen["id"])
    return {
        "token": token,
        "expires_at": exp.isoformat(),
        "user": {"id": str(user["id"]), "username": user["username"], "display_name": user["display_name"]},
        "tenant": {
            "id": str(chosen["id"]),
            "slug": chosen["slug"],
            "name": chosen["name"],
            "is_demo": chosen["is_demo"],
            "role": chosen["role"],
        },
        "tenants": [{"slug": t["slug"], "role": t["role"]} for t in tenants],
    }


@router.get("/me")
def me(p: Principal = Depends(principal)) -> dict[str, str]:
    return {
        "user_id": str(p.user_id),
        "username": p.username,
        "tenant_id": str(p.tenant_id),
        "tenant_slug": p.tenant_slug,
        "role": p.role,
    }
