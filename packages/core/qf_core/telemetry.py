"""Structured JSON logging, Prometheus metrics, and optional OpenTelemetry tracing.

Telemetry is never on the correctness path: if the OTLP endpoint is unset or down, spans are
dropped and processing continues. Metric labels are bounded (service, outcome, cohort, kind);
event, device, and tenant identifiers go into logs/traces only.
"""

from __future__ import annotations

import json
import logging
import sys
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any

from opentelemetry import context as otel_context
from opentelemetry import trace
from opentelemetry.propagate import extract, inject
from prometheus_client import Counter, Gauge, Histogram

from .settings import get_settings

_configured = False

INGEST_TOTAL = Counter("qf_ingest_total", "Event admission outcomes", ["outcome"])
API_LATENCY = Histogram(
    "qf_api_request_seconds",
    "API request latency",
    ["route", "method", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)
OUTBOX_PENDING = Gauge("qf_outbox_pending", "Undelivered outbox records (all tenants)")
OUTBOX_OLDEST_AGE = Gauge("qf_outbox_oldest_age_seconds", "Age of the oldest undelivered outbox record")
RELAY_PUBLISHED = Counter("qf_relay_published_total", "Outbox records published or dispatched", ["mode", "outcome"])
SCORED_TOTAL = Counter("qf_scored_total", "Scoring outcomes", ["outcome", "cohort"])
SCORE_LATENCY = Histogram(
    "qf_score_seconds",
    "Model inference time incl. injected demo latency",
    ["cohort"],
    buckets=(0.001, 0.005, 0.01, 0.05, 0.1, 0.25, 0.5, 1, 2),
)
E2E_LATENCY = Histogram(
    "qf_e2e_seconds",
    "Server acceptance to persisted prediction",
    ["cohort"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30, 60),
)
MODEL_LOAD = Histogram(
    "qf_model_load_seconds", "Artifact fetch+verify+deserialize time", buckets=(0.01, 0.05, 0.1, 0.5, 1, 5)
)
DLQ_TOTAL = Counter("qf_dlq_total", "Dead-lettered records", ["failure_type"])
JOBS_TOTAL = Counter("qf_jobs_total", "Job outcomes", ["kind", "outcome"])
JOB_LEASE_LOST = Counter("qf_job_lease_lost_total", "Fenced operations rejected after lease loss", ["kind"])
CONSUMER_LAG = Gauge("qf_consumer_lag_messages", "Kafka consumer lag by partition", ["partition"])
INCIDENTS_OPENED = Counter("qf_incidents_opened_total", "Incidents opened by the detector", ["kind"])
ACTIONS_TOTAL = Counter("qf_actions_total", "Release action execution attempts", ["outcome"])
LLM_BUDGET = Gauge("qf_llm_budget_usd", "Assistant budget state for the current period", ["state"])
ASSISTANT_TOOL_DENIED = Counter("qf_assistant_tool_denied_total", "Assistant tool calls denied by policy")
DEMO_ACTIVE = Gauge("qf_demo_active", "1 while a demo session/replay is intentionally running")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span().get_span_context()
        doc: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
            "service": get_settings().service_name,
        }
        if span.is_valid:
            doc["trace_id"] = f"{span.trace_id:032x}"
            doc["span_id"] = f"{span.span_id:016x}"
        extra = getattr(record, "qf", None)
        if isinstance(extra, dict):
            doc.update(extra)
        if record.exc_info:
            doc["exc"] = self.formatException(record.exc_info)
        return json.dumps(doc, default=str)


def configure(service_name: str | None = None) -> None:
    global _configured
    if _configured:
        return
    s = get_settings()
    name = service_name or s.service_name
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    for noisy in ("uvicorn.access", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider

    provider = TracerProvider(resource=Resource.create({"service.name": name, "deployment.environment": s.env}))
    if s.otel_endpoint:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=s.otel_endpoint, insecure=True)))
    trace.set_tracer_provider(provider)
    _configured = True


def tracer() -> trace.Tracer:
    return trace.get_tracer("qualityflow")


def current_trace_ids() -> tuple[str | None, str | None]:
    """Return (trace_id, traceparent) for the active span, if any."""
    ctx = trace.get_current_span().get_span_context()
    if not ctx.is_valid:
        return None, None
    carrier: dict[str, str] = {}
    inject(carrier)
    return f"{ctx.trace_id:032x}", carrier.get("traceparent")


@contextmanager
def span_from_traceparent(name: str, traceparent: str | None, **attrs: Any):  # type: ignore[no-untyped-def]
    ctx = extract({"traceparent": traceparent}) if traceparent else otel_context.get_current()
    with tracer().start_as_current_span(name, context=ctx, kind=trace.SpanKind.CONSUMER) as span:
        for k, v in attrs.items():
            if v is not None:
                span.set_attribute(k, str(v))
        yield span


def log(logger: logging.Logger, level: int, msg: str, **fields: Any) -> None:
    logger.log(level, msg, extra={"qf": fields})
