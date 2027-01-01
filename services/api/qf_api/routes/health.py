from __future__ import annotations

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from qf_core.db import scalar, system_tx

from ..deps import engine

router = APIRouter(tags=["health"])


@router.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "live"}


@router.get("/health/ready")
def ready(eng: Engine = Depends(engine)) -> JSONResponse:
    """Readiness requires only the durability dependency (PostgreSQL). Kafka is decoupled by the outbox."""
    checks = {}
    try:
        with system_tx(eng) as conn:
            scalar(conn, "SELECT 1")
        checks["database"] = "ok"
    except SQLAlchemyError:
        checks["database"] = "unavailable"
    ok = all(v == "ok" for v in checks.values())
    return JSONResponse({"status": "ready" if ok else "not_ready", "checks": checks}, status_code=200 if ok else 503)
