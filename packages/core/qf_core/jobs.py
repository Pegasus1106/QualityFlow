"""Durable PostgreSQL job queue with fenced leases.

Acquisition uses a short ``FOR UPDATE SKIP LOCKED`` transaction and increments
``lease_generation``. Heartbeats and completion compare both owner and generation, so a
worker whose lease expired cannot report success after another worker took over.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import IntegrityError

from .db import one, system_tx
from .errors import QFError


@dataclass(frozen=True)
class Lease:
    job_id: uuid.UUID
    tenant_id: uuid.UUID
    kind: str
    payload: dict[str, Any]
    owner: str
    generation: int
    attempts: int
    max_attempts: int


class LeaseLost(Exception):
    """Raised when a fenced operation finds that this worker no longer holds the lease."""


def enqueue(
    conn: Connection,
    *,
    tenant_id: uuid.UUID | str,
    kind: str,
    payload: dict[str, Any],
    created_by: uuid.UUID | str | None,
    max_attempts: int = 3,
) -> uuid.UUID:
    try:
        with conn.begin_nested():
            row = conn.execute(
                text(
                    "INSERT INTO jobs (tenant_id, kind, payload, created_by, max_attempts)"
                    " VALUES (:t, :k, CAST(:p AS jsonb), :c, :m) RETURNING id"
                ),
                {
                    "t": str(tenant_id),
                    "k": kind,
                    "p": json.dumps(payload, default=str),
                    "c": str(created_by) if created_by else None,
                    "m": max_attempts,
                },
            ).scalar_one()
    except IntegrityError as exc:
        if "jobs_one_active_per_kind" in str(exc.orig):
            raise QFError(
                "QUOTA_EXCEEDED",
                f"A {kind} job is already active for this tenant; wait for it to finish.",
                retry_after_s=30,
            ) from exc
        raise
    return uuid.UUID(str(row))


def acquire(engine: Engine, owner: str, lease_s: int, kinds: list[str] | None = None) -> Lease | None:
    """Lease one runnable job: queued and due, or running with an expired lease (recovery)."""
    kind_filter = "AND kind = ANY(:kinds)" if kinds else ""
    with system_tx(engine) as conn:
        row = one(
            conn,
            f"""
            SELECT id FROM jobs
            WHERE ((status = 'queued' AND run_after <= now())
                OR (status = 'running' AND lease_expires_at < now()))
              {kind_filter}
            ORDER BY run_after
            FOR UPDATE SKIP LOCKED
            LIMIT 1
            """,
            {"kinds": kinds} if kinds else {},
        )
        if row is None:
            return None
        job = one(
            conn,
            """
            UPDATE jobs SET status = 'running', lease_owner = :o, lease_generation = lease_generation + 1,
                   lease_expires_at = now() + make_interval(secs => :l), heartbeat_at = now(),
                   attempts = attempts + 1, updated_at = now()
            WHERE id = :id
            RETURNING id, tenant_id, kind, payload, lease_generation, attempts, max_attempts
            """,
            {"o": owner, "l": lease_s, "id": row["id"]},
        )
        assert job is not None
        if job["attempts"] > job["max_attempts"]:
            conn.execute(
                text(
                    "UPDATE jobs SET status='failed', finished_at=now(), error=CAST(:e AS jsonb),"
                    " lease_owner=NULL, lease_expires_at=NULL WHERE id=:id"
                ),
                {
                    "id": job["id"],
                    "e": json.dumps(
                        {"code": "ATTEMPTS_EXHAUSTED", "message": "Lease expired too many times; job stopped."}
                    ),
                },
            )
            return None
    return Lease(
        job_id=job["id"],
        tenant_id=job["tenant_id"],
        kind=job["kind"],
        payload=job["payload"],
        owner=owner,
        generation=int(job["lease_generation"]),
        attempts=job["attempts"],
        max_attempts=job["max_attempts"],
    )


def assert_lease(conn: Connection, lease: Lease) -> None:
    """Lock the job row and verify fencing inside the caller's transaction."""
    row = one(
        conn,
        "SELECT lease_owner, lease_generation, status FROM jobs WHERE id = :id FOR UPDATE",
        {"id": lease.job_id},
    )
    if (
        row is None
        or row["status"] != "running"
        or row["lease_owner"] != lease.owner
        or int(row["lease_generation"]) != lease.generation
    ):
        raise LeaseLost(f"job {lease.job_id} lease generation {lease.generation} no longer held")


def heartbeat(engine: Engine, lease: Lease, lease_s: int, progress: dict[str, Any] | None = None) -> None:
    with system_tx(engine) as conn:
        res = conn.execute(
            text(
                "UPDATE jobs SET heartbeat_at = now(), lease_expires_at = now() + make_interval(secs => :l),"
                " progress = COALESCE(CAST(:p AS jsonb), progress), updated_at = now()"
                " WHERE id = :id AND lease_owner = :o AND lease_generation = :g AND status = 'running'"
            ),
            {
                "l": lease_s,
                "id": lease.job_id,
                "o": lease.owner,
                "g": lease.generation,
                "p": json.dumps(progress) if progress is not None else None,
            },
        )
        if res.rowcount != 1:
            raise LeaseLost(f"heartbeat rejected for job {lease.job_id}")


def complete(conn: Connection, lease: Lease, result: dict[str, Any]) -> None:
    """Mark success inside the caller's transaction (which also writes the job's durable effects)."""
    assert_lease(conn, lease)
    conn.execute(
        text(
            "UPDATE jobs SET status='succeeded', result=CAST(:r AS jsonb), finished_at=now(), updated_at=now(),"
            " lease_owner=NULL, lease_expires_at=NULL WHERE id=:id"
        ),
        {"id": lease.job_id, "r": json.dumps(result, default=str)},
    )


def fail(engine: Engine, lease: Lease, error: dict[str, Any], retryable: bool) -> None:
    with system_tx(engine) as conn:
        try:
            assert_lease(conn, lease)
        except LeaseLost:
            return
        if retryable and lease.attempts < lease.max_attempts:
            backoff = min(300, 5 * 2 ** (lease.attempts - 1))
            conn.execute(
                text(
                    "UPDATE jobs SET status='queued', error=CAST(:e AS jsonb), lease_owner=NULL,"
                    " lease_expires_at=NULL, run_after = now() + make_interval(secs => :b), updated_at=now()"
                    " WHERE id=:id"
                ),
                {"id": lease.job_id, "e": json.dumps(error, default=str), "b": backoff},
            )
        else:
            conn.execute(
                text(
                    "UPDATE jobs SET status='failed', error=CAST(:e AS jsonb), finished_at=now(), updated_at=now(),"
                    " lease_owner=NULL, lease_expires_at=NULL WHERE id=:id"
                ),
                {"id": lease.job_id, "e": json.dumps(error, default=str)},
            )
