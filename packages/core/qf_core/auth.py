"""Authentication helpers using maintained libraries (bcrypt, PyJWT). No custom crypto."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import bcrypt
import jwt

from .settings import get_settings

ROLE_RANK = {"viewer": 1, "engineer": 2, "admin": 3}


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    username: str
    tenant_id: uuid.UUID
    tenant_slug: str
    role: str

    def has(self, role: str) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10)).decode()


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), password_hash.encode())
    except ValueError:
        return False


def issue_token(user_id: uuid.UUID, tenant_id: uuid.UUID) -> tuple[str, datetime]:
    """The token carries identity and selected tenant only. Role is re-read from memberships per request."""
    s = get_settings()
    now = datetime.now(UTC)
    exp = now + timedelta(minutes=s.jwt_ttl_minutes)
    token = jwt.encode(
        {
            "sub": str(user_id),
            "tid": str(tenant_id),
            "iat": now,
            "exp": exp,
            "iss": s.jwt_issuer,
            "jti": str(uuid.uuid4()),
        },
        s.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    return token, exp


def decode_token(token: str) -> dict[str, str]:
    s = get_settings()
    claims: dict[str, str] = jwt.decode(
        token,
        s.jwt_secret.get_secret_value(),
        algorithms=["HS256"],
        issuer=s.jwt_issuer,
        options={"require": ["exp", "sub", "tid", "iss"]},
    )
    return claims
