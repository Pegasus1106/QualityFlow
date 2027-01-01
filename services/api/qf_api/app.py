from __future__ import annotations

import logging
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from opentelemetry import trace
from opentelemetry.propagate import extract
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy.exc import DBAPIError, OperationalError

from qf_core.errors import QFError
from qf_core.settings import get_settings
from qf_core.telemetry import API_LATENCY, configure, log, tracer

from .routes import (
    audit_routes,
    datasets,
    events,
    health,
    incidents,
    models,
    ops,
    releases,
    sessions,
)

logger = logging.getLogger("qf.api")


def create_app() -> FastAPI:
    configure("qf-api")
    app = FastAPI(
        title="QualityFlow API",
        version="0.1.0",
        description="Simulated manufacturing-quality ML platform. All machine data and identities are simulated.",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/v1/docs",
        redoc_url=None,
    )
    s = get_settings()
    if s.env in ("local", "test", "demo"):
        app.add_middleware(
            CORSMiddleware,
            allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
            allow_methods=["*"],
            allow_headers=["*"],
            expose_headers=["Retry-After", "X-Request-Id"],
        )

    @app.middleware("http")
    async def context_mw(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("X-Request-Id") or str(uuid.uuid4())
        if len(rid) > 64:
            rid = str(uuid.uuid4())
        request.state.request_id = rid
        route = request.scope.get("route")
        t0 = time.perf_counter()
        ctx = extract(dict(request.headers))
        with tracer().start_as_current_span(
            f"{request.method} {request.url.path}", context=ctx, kind=trace.SpanKind.SERVER
        ) as span:
            span.set_attribute("http.request_id", rid)
            response = await call_next(request)
            span.set_attribute("http.status_code", response.status_code)
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        API_LATENCY.labels(path, request.method, str(response.status_code)).observe(time.perf_counter() - t0)
        response.headers["X-Request-Id"] = rid
        return response

    def err(request: Request, exc: QFError) -> JSONResponse:
        headers = {"Retry-After": str(exc.retry_after_s)} if exc.retry_after_s is not None else {}
        return JSONResponse(
            exc.body(getattr(request.state, "request_id", "unknown")), status_code=exc.status, headers=headers
        )

    @app.exception_handler(QFError)
    async def qf_error(request: Request, exc: QFError) -> JSONResponse:
        return err(request, exc)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        details = [{"path": "$." + ".".join(str(x) for x in e["loc"][1:]), "message": e["msg"]} for e in exc.errors()]
        return err(request, QFError("INVALID_INPUT", "Request validation failed", details=details))

    @app.exception_handler(OperationalError)
    async def db_down(request: Request, exc: OperationalError) -> JSONResponse:
        log(logger, logging.ERROR, "database unavailable", error=str(exc.orig)[:200])
        return err(
            request,
            QFError("DEPENDENCY_UNAVAILABLE", "The database is unavailable; nothing was accepted.", retry_after_s=10),
        )

    @app.exception_handler(DBAPIError)
    async def db_error(request: Request, exc: DBAPIError) -> JSONResponse:
        if exc.connection_invalidated:
            return err(
                request,
                QFError("DEPENDENCY_UNAVAILABLE", "Database connection lost; nothing was accepted.", retry_after_s=10),
            )
        log(logger, logging.ERROR, "database error", error=str(exc.orig)[:300])
        return JSONResponse(
            {
                "error": {"code": "DEPENDENCY_UNAVAILABLE", "message": "Database error"},
                "request_id": getattr(request.state, "request_id", "unknown"),
            },
            status_code=500,
        )

    @app.get("/metrics", include_in_schema=False)
    def metrics() -> PlainTextResponse:
        return PlainTextResponse(generate_latest().decode(), media_type=CONTENT_TYPE_LATEST)

    app.include_router(health.router)
    for r in (sessions, datasets, events, models, releases, incidents, audit_routes, ops):
        app.include_router(r.router, prefix="/api/v1")
    return app


app = create_app()
