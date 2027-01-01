"""Outbox relay.

``direct`` mode (core profile): leases outbox rows and scores them in-process.
``kafka`` mode (streaming profile): publishes leased rows to Kafka, waits for broker
acknowledgement, then marks them published. A crash between acknowledgement and marking
republishes the record; the scorer's idempotent insert absorbs the duplicate.
"""

from __future__ import annotations

import json
import logging
import os
import socket
import time
from typing import Any

from sqlalchemy import Engine, text
from sqlalchemy.exc import OperationalError

from qf_core.db import all_rows, one, system_tx, worker_engine
from qf_core.settings import get_settings
from qf_core.telemetry import OUTBOX_OLDEST_AGE, OUTBOX_PENDING, RELAY_PUBLISHED, log, span_from_traceparent

from .faults import crash_point
from .scoring import process_envelope, record_dlq

logger = logging.getLogger("qf.relay")


def lease_batch(engine: Engine, owner: str, limit: int, lease_s: int) -> list[dict[str, Any]]:
    with system_tx(engine) as conn:
        return all_rows(
            conn,
            """
            UPDATE outbox SET lease_owner = :o, lease_expires_at = clock_timestamp() + make_interval(secs => :l),
                   attempts = attempts + 1
            WHERE id IN (
              SELECT id FROM outbox
              WHERE published_at IS NULL AND (lease_expires_at IS NULL OR lease_expires_at < clock_timestamp())
              ORDER BY created_at
              FOR UPDATE SKIP LOCKED
              LIMIT :n)
            RETURNING id, tenant_id, topic, message_key, payload, headers, created_at
            """,
            {"o": owner, "l": lease_s, "n": limit},
        )


def mark_published(engine: Engine, ids: list[str], error: str | None = None) -> None:
    if not ids:
        return
    with system_tx(engine) as conn:
        conn.execute(
            text(
                "UPDATE outbox SET published_at = clock_timestamp(), lease_owner = NULL, lease_expires_at = NULL,"
                " last_error = :e WHERE id = ANY(CAST(:ids AS uuid[])) AND published_at IS NULL"
            ),
            {"ids": ids, "e": error},
        )


def release_lease(engine: Engine, msg_id: str, error: str, delay_s: int) -> None:
    with system_tx(engine) as conn:
        conn.execute(
            text(
                "UPDATE outbox SET lease_owner = NULL, last_error = :e,"
                " lease_expires_at = clock_timestamp() + make_interval(secs => :d) WHERE id = :id"
            ),
            {"id": msg_id, "e": error[:500], "d": delay_s},
        )


def update_gauges(engine: Engine) -> dict[str, Any]:
    with system_tx(engine) as conn:
        row = one(conn, "SELECT pending, oldest_age_s FROM qf_outbox_stats()")
    assert row is not None
    OUTBOX_PENDING.set(row["pending"])
    OUTBOX_OLDEST_AGE.set(row["oldest_age_s"])
    return row


def run_direct_once(engine: Engine, owner: str, batch: int = 50) -> int:
    s = get_settings()
    rows = lease_batch(engine, owner, batch, s.outbox_lease_s)
    for r in rows:
        env = r["payload"]
        tp = (r["headers"] or {}).get("traceparent")
        with span_from_traceparent("score.direct", tp, event_id=env.get("event_id")) as span:
            trace_id = f"{span.get_span_context().trace_id:032x}"
            try:
                out = process_envelope(engine, env, worker=owner, trace_id=trace_id, source="direct")
            except OperationalError as exc:
                # Transient database failure: keep the record pending; lease expiry retries it.
                log(logger, logging.WARNING, "database unavailable while scoring; will retry", error=str(exc)[:200])
                RELAY_PUBLISHED.labels("direct", "retry").inc()
                time.sleep(1)
                return 0
        if out.status == "quarantined":
            with system_tx(engine) as conn:
                record_dlq(
                    conn,
                    tenant_id=None,
                    source="direct",
                    failure_type=out.failure_type or "QUARANTINED",
                    detail=out.detail or "",
                    event_ref={"event_id": env.get("event_id"), "message_id": str(r["id"])},
                    correlation_id=trace_id,
                )
        mark_published(engine, [str(r["id"])], None if out.status in ("scored", "duplicate") else out.status)
        RELAY_PUBLISHED.labels("direct", out.status).inc()
    return len(rows)


def run_kafka_once(engine: Engine, producer: Any, owner: str, batch: int = 200) -> int:
    s = get_settings()
    rows = lease_batch(engine, owner, batch, s.outbox_lease_s)
    if not rows:
        return 0
    acked: list[str] = []
    failed: list[tuple[str, str]] = []

    def on_delivery(mid: str) -> Any:
        # Bind the outbox ID per message: delivery reports do not reliably carry produced headers.
        def cb(err: Any, _msg: Any) -> None:
            if err is None:
                acked.append(mid)
            else:
                failed.append((mid, str(err)))

        return cb

    for r in rows:
        headers = [("qf-message-id", str(r["id"]).encode())]
        tp = (r["headers"] or {}).get("traceparent")
        if tp:
            headers.append(("traceparent", tp.encode()))
        producer.produce(
            r["topic"],
            key=r["message_key"].encode(),
            value=json.dumps(r["payload"]).encode(),
            headers=headers,
            on_delivery=on_delivery(str(r["id"])),
        )
        producer.poll(0)
    remaining = producer.flush(30)
    if remaining:
        log(logger, logging.WARNING, "kafka flush timed out; unacknowledged records stay pending", remaining=remaining)
    crash_point("relay_after_publish_before_mark")
    mark_published(engine, acked)
    for mid, err in failed:
        release_lease(engine, mid, err, delay_s=5)
    RELAY_PUBLISHED.labels("kafka", "published").inc(len(acked))
    RELAY_PUBLISHED.labels("kafka", "failed").inc(len(failed))
    return len(rows)


def make_producer() -> Any:
    from confluent_kafka import Producer

    s = get_settings()
    return Producer(
        {
            "bootstrap.servers": s.kafka_bootstrap,
            "acks": "all",
            "enable.idempotence": True,
            "linger.ms": 5,
            "message.timeout.ms": 30000,
            "retry.backoff.ms": 200,
            "retry.backoff.max.ms": 2000,
            "client.id": f"qf-relay-{socket.gethostname()}",
        }
    )


def main() -> None:
    from prometheus_client import start_http_server

    from qf_core.telemetry import configure

    configure("qf-relay")
    s = get_settings()
    start_http_server(int(os.environ.get("QF_METRICS_PORT", "9101")))
    engine = worker_engine()
    owner = f"relay-{socket.gethostname()}-{os.getpid()}"
    producer = make_producer() if s.delivery_mode == "kafka" else None
    log(logger, logging.INFO, "relay started", mode=s.delivery_mode, owner=owner)
    last_gauge = 0.0
    while True:
        try:
            n = run_kafka_once(engine, producer, owner) if producer else run_direct_once(engine, owner)
            if time.monotonic() - last_gauge > 5:
                update_gauges(engine)
                last_gauge = time.monotonic()
        except OperationalError as exc:
            log(logger, logging.WARNING, "database unavailable; relay pausing", error=str(exc)[:200])
            n = 0
            time.sleep(2)
        if n == 0:
            time.sleep(0.2)


if __name__ == "__main__":
    main()
