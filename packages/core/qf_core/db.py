"""Database access with transaction-local tenant context.

Every tenant-scoped unit of work runs inside ``tenant_tx``, which issues
``set_config('app.tenant_id', ..., true)`` (equivalent to ``SET LOCAL``). The setting
is discarded at commit/rollback, so a pooled connection never carries a previous
tenant into the next request. Row-level security policies read this setting.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from functools import lru_cache
from typing import Any

from sqlalchemy import Connection, Engine, create_engine, text

from .settings import get_settings


@lru_cache(maxsize=4)
def get_engine(url: str | None = None, pool_size: int | None = None) -> Engine:
    s = get_settings()
    return create_engine(
        url or s.database_url,
        pool_size=pool_size or s.db_pool_size,
        max_overflow=5,
        pool_pre_ping=True,
        pool_recycle=1800,
        connect_args={"connect_timeout": 5, "application_name": s.service_name},
    )


def worker_engine() -> Engine:
    s = get_settings()
    return get_engine(s.worker_database_url)


@contextmanager
def tenant_tx(engine: Engine, tenant_id: uuid.UUID | str) -> Iterator[Connection]:
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', :t, true)"), {"t": str(tenant_id)})
        yield conn


@contextmanager
def system_tx(engine: Engine) -> Iterator[Connection]:
    """Transaction without tenant context; RLS exposes no tenant rows except system queues."""
    with engine.begin() as conn:
        conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
        yield conn


def one(conn: Connection, sql: str, params: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    row = conn.execute(text(sql), dict(params or {})).mappings().first()
    return dict(row) if row is not None else None


def all_rows(conn: Connection, sql: str, params: Mapping[str, Any] | None = None) -> list[dict[str, Any]]:
    return [dict(r) for r in conn.execute(text(sql), dict(params or {})).mappings().all()]


def scalar(conn: Connection, sql: str, params: Mapping[str, Any] | None = None) -> Any:
    return conn.execute(text(sql), dict(params or {})).scalar()
