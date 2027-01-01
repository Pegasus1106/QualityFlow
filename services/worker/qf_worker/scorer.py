"""Kafka scoring consumer (group qualityflow.scorers.v1).

Sequential per-message handling with manual, synchronous offset commits after durable
database effects. Offsets therefore only ever advance contiguously. On a transient database
failure all assigned partitions are paused, the same message is retried with exponential
backoff plus jitter, and the consumer keeps polling to stay in the group. A poison or
quarantined record is acknowledged by the DLQ topic *before* its source offset is committed;
if the DLQ is unavailable the source offset does not move.
"""

from __future__ import annotations

import json
import logging
import os
import random
import socket
import time
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from qf_core.db import system_tx, worker_engine
from qf_core.settings import get_settings
from qf_core.telemetry import CONSUMER_LAG, configure, log, span_from_traceparent

from .faults import crash_point
from .scoring import Outcome, process_envelope, record_dlq

logger = logging.getLogger("qf.scorer")


def _headers(msg: Any) -> dict[str, str]:
    out = {}
    for k, v in msg.headers() or []:
        out[k] = v.decode() if isinstance(v, bytes) else v
    return out


class DlqUnavailable(Exception):
    pass


def publish_dlq(
    producer: Any,
    msg: Any,
    failure_type: str,
    detail: str,
    attempts: int,
    correlation_id: str | None,
    event_ref: dict[str, Any],
) -> None:
    s = get_settings()
    errors: list[str] = []
    doc = {
        "dlq_version": 1,
        "failure_type": failure_type,
        "detail": detail[:1000],
        "attempts": attempts,
        "correlation_id": correlation_id,
        "event_ref": event_ref,
        "source": {"topic": msg.topic(), "partition": msg.partition(), "offset": msg.offset()},
        "schema_version": 1,
    }
    producer.produce(
        s.kafka_dlq_topic,
        key=msg.key(),
        value=json.dumps(doc).encode(),
        on_delivery=lambda err, _m: errors.append(str(err)) if err else None,
    )
    remaining = producer.flush(10)
    if remaining or errors:
        raise DlqUnavailable(errors[0] if errors else "DLQ flush timed out")


def handle(engine: Engine, producer: Any, msg: Any, worker: str) -> Outcome:
    hdrs = _headers(msg)
    with span_from_traceparent(
        "score.kafka", hdrs.get("traceparent"), partition=msg.partition(), offset=msg.offset()
    ) as span:
        trace_id = f"{span.get_span_context().trace_id:032x}"
        try:
            envelope = json.loads(msg.value())
        except (json.JSONDecodeError, UnicodeDecodeError, TypeError):
            envelope = None
        if not isinstance(envelope, dict):
            out = Outcome("quarantined", "MALFORMED_RECORD", "record value is not a JSON object")
        else:
            out = process_envelope(engine, envelope, worker=worker, trace_id=trace_id, source="kafka")
        if out.status in ("quarantined", "failed"):
            ref = {
                "event_id": (envelope or {}).get("event_id") if isinstance(envelope, dict) else None,
                "message_id": hdrs.get("qf-message-id"),
            }
            publish_dlq(producer, msg, out.failure_type or "UNKNOWN", out.detail or "", 1, trace_id, ref)
            if out.status == "quarantined":
                with system_tx(engine) as conn:
                    record_dlq(
                        conn,
                        tenant_id=None,
                        source="kafka",
                        failure_type=out.failure_type or "QUARANTINED",
                        detail=out.detail or "",
                        event_ref=ref,
                        correlation_id=trace_id,
                    )
        return out


def update_lag(consumer: Any) -> None:
    from confluent_kafka import TopicPartition

    try:
        for tp in consumer.assignment():
            lo, hi = consumer.get_watermark_offsets(tp, timeout=2, cached=False)
            committed = consumer.committed([TopicPartition(tp.topic, tp.partition)], timeout=2)[0].offset
            pos = committed if committed >= 0 else lo
            CONSUMER_LAG.labels(str(tp.partition)).set(max(0, hi - pos))
    except Exception as exc:  # noqa: BLE001 - lag is best-effort telemetry, never correctness
        log(logger, logging.DEBUG, "lag update failed", error=str(exc))


class ScorerLoop:
    """One consumer's sequential poll -> handle -> commit cycle."""

    def __init__(self, engine: Engine, consumer: Any, producer: Any, worker: str, max_retries: int | None = None):
        self.engine, self.consumer, self.producer, self.worker = engine, consumer, producer, worker
        self.max_retries = max_retries
        self._last_lag = 0.0

    def step(self, timeout: float = 1.0) -> Outcome | None:
        from confluent_kafka import KafkaException, TopicPartition

        msg = self.consumer.poll(timeout)
        if time.monotonic() - self._last_lag > 10:
            update_lag(self.consumer)
            self._last_lag = time.monotonic()
        if msg is None:
            return None
        if msg.error():
            log(logger, logging.WARNING, "consumer error", error=str(msg.error()))
            return None
        attempt = 0
        paused = False
        try:
            while True:
                try:
                    out = handle(self.engine, self.producer, msg, self.worker)
                    break
                except (OperationalError, DlqUnavailable) as exc:
                    attempt += 1
                    if self.max_retries is not None and attempt > self.max_retries:
                        # Give up *without* committing: the record is redelivered to the next consumer.
                        self.consumer.seek(TopicPartition(msg.topic(), msg.partition(), msg.offset()))
                        raise
                    if not paused:
                        self.consumer.pause(self.consumer.assignment())
                        paused = True
                    delay = min(30.0, 0.5 * 2 ** min(attempt, 6)) * (0.5 + random.random() / 2)
                    if self.max_retries is not None:
                        delay = min(delay, 0.2)
                    log(
                        logger,
                        logging.WARNING,
                        "dependency unavailable; offset held",
                        error=str(exc)[:200],
                        attempt=attempt,
                        partition=msg.partition(),
                        offset=msg.offset(),
                        retry_in_s=round(delay, 2),
                    )
                    end = time.monotonic() + delay
                    while time.monotonic() < end:
                        self.consumer.poll(0.2)  # keep group membership while paused (returns nothing)
        finally:
            if paused:
                self.consumer.resume(self.consumer.assignment())
        crash_point("scorer_after_commit_before_offset")
        try:
            self.consumer.commit(
                offsets=[TopicPartition(msg.topic(), msg.partition(), msg.offset() + 1)], asynchronous=False
            )
        except KafkaException as exc:
            log(logger, logging.WARNING, "offset commit failed; record will be redelivered", error=str(exc))
        return out


def make_consumer(group: str | None = None, worker: str = "scorer") -> Any:
    from confluent_kafka import Consumer

    s = get_settings()
    return Consumer(
        {
            "bootstrap.servers": s.kafka_bootstrap,
            "group.id": group or s.kafka_group,
            "enable.auto.commit": False,
            "enable.auto.offset.store": False,
            "auto.offset.reset": "earliest",
            "max.poll.interval.ms": 300000,
            "session.timeout.ms": 30000,
            "client.id": worker,
        }
    )


def make_dlq_producer() -> Any:
    from confluent_kafka import Producer

    s = get_settings()
    return Producer(
        {"bootstrap.servers": s.kafka_bootstrap, "acks": "all", "enable.idempotence": True, "message.timeout.ms": 10000}
    )


def main() -> None:
    from prometheus_client import start_http_server

    configure("qf-scorer")
    s = get_settings()
    start_http_server(int(os.environ.get("QF_METRICS_PORT", "9102")))
    engine = worker_engine()
    worker = f"scorer-{socket.gethostname()}-{os.getpid()}"
    consumer = make_consumer(worker=worker)
    consumer.subscribe([s.kafka_topic])
    loop = ScorerLoop(engine, consumer, make_dlq_producer(), worker)
    log(logger, logging.INFO, "scorer started", worker=worker, topic=s.kafka_topic, group=s.kafka_group)
    try:
        while True:
            loop.step(1.0)
    finally:
        consumer.close()


if __name__ == "__main__":
    main()
