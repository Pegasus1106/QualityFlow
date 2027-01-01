"""Kafka delivery semantics against a real broker and PostgreSQL (doc 02 §5, doc 05 F03-F09).

Each test uses fresh topics and a fresh consumer group so results are independent.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterator
from typing import Any

import pytest

from conftest import login, make_event
from qf_core.db import scalar, system_tx, tenant_tx

pytestmark = pytest.mark.streaming
BOOTSTRAP = os.environ.get("QF_TEST_KAFKA", "localhost:59092")


@pytest.fixture()
def topics(monkeypatch: Any) -> Iterator[dict[str, str]]:
    ck = pytest.importorskip("confluent_kafka")
    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": BOOTSTRAP})
    try:
        admin.list_topics(timeout=3)
    except ck.KafkaException:
        pytest.skip("Kafka not reachable; start the streaming profile")
    sfx = uuid.uuid4().hex[:8]
    names = {"topic": f"qf.test.readings.{sfx}", "dlq": f"qf.test.dlq.{sfx}", "group": f"qf.test.group.{sfx}"}
    futs = admin.create_topics([NewTopic(names["topic"], 3, 1), NewTopic(names["dlq"], 1, 1)])
    for f in futs.values():
        f.result(10)
    from qf_core.settings import get_settings

    s = get_settings()
    monkeypatch.setattr(s, "kafka_bootstrap", BOOTSTRAP)
    monkeypatch.setattr(s, "kafka_topic", names["topic"])
    monkeypatch.setattr(s, "kafka_dlq_topic", names["dlq"])
    monkeypatch.setattr(s, "kafka_group", names["group"])
    yield names
    admin.delete_topics([names["topic"], names["dlq"]])


def _loop(worker_eng: Any, topics: dict[str, str], max_retries: int | None = 2) -> Any:
    from qf_worker.scorer import ScorerLoop, make_consumer, make_dlq_producer

    c = make_consumer(topics["group"], "test-scorer")
    c.subscribe([topics["topic"]])
    return ScorerLoop(worker_eng, c, make_dlq_producer(), "test-scorer", max_retries=max_retries)


def _drain(loop: Any, want: int, timeout_s: float = 30) -> list[Any]:
    outs: list[Any] = []
    end = time.monotonic() + timeout_s
    while len(outs) < want and time.monotonic() < end:
        o = loop.step(0.5)
        if o is not None:
            outs.append(o)
    return outs


def _dlq_messages(topics: dict[str, str], n: int, timeout_s: float = 15) -> list[dict[str, Any]]:
    from confluent_kafka import Consumer

    c = Consumer(
        {
            "bootstrap.servers": BOOTSTRAP,
            "group.id": f"dlq-reader-{uuid.uuid4().hex[:6]}",
            "auto.offset.reset": "earliest",
        }
    )
    c.subscribe([topics["dlq"]])
    out, end = [], time.monotonic() + timeout_s
    while len(out) < n and time.monotonic() < end:
        m = c.poll(0.5)
        if m is not None and not m.error():
            out.append(json.loads(m.value()))
    c.close()
    return out


def _committed(topics: dict[str, str]) -> int:
    from confluent_kafka import Consumer, TopicPartition

    c = Consumer({"bootstrap.servers": BOOTSTRAP, "group.id": topics["group"]})
    parts = c.committed([TopicPartition(topics["topic"], p) for p in range(3)], timeout=10)
    c.close()
    return sum(max(0, tp.offset) for tp in parts)


def test_outbox_to_kafka_to_prediction(
    client: Any, world: dict[str, Any], worker_eng: Any, topics: dict[str, str]
) -> None:
    from qf_worker.relay import make_producer, run_kafka_once

    h = login(client, "a_engineer")
    evs = [make_event(device_id=f"sim-device-{i:04d}") for i in range(12)]
    for e in evs:
        client.post("/api/v1/events", json=e, headers=h)
    assert run_kafka_once(worker_eng, make_producer(), "relay-t") == 12
    with system_tx(worker_eng) as c:  # acknowledged records must be marked, not left for re-lease
        assert scalar(c, "SELECT count(*) FROM outbox WHERE published_at IS NULL") == 0
    loop = _loop(worker_eng, topics)
    outs = _drain(loop, 12)
    assert [o.status for o in outs].count("scored") == 12
    assert _committed(topics) == 12
    rec = client.get(f"/api/v1/receipts/{evs[0]['event_id']}", headers=h).json()
    assert rec["status"] == "processed"
    with tenant_tx(worker_eng, world["tenants"]["plant-a"]["id"]) as c:
        # Trace context crossed Kafka: prediction trace_id equals the API request's trace id.
        same = scalar(
            c,
            """SELECT count(*) FROM predictions p JOIN ingest_events e ON e.event_id = p.event_id
                            WHERE p.trace_id = e.trace_id""",
        )
    assert same == 12
    loop.consumer.close()


def test_f03_republish_after_relay_crash_is_deduplicated(
    client: Any, world: dict[str, Any], worker_eng: Any, topics: dict[str, str], monkeypatch: Any
) -> None:
    from qf_worker import relay

    h = login(client, "a_engineer")
    client.post("/api/v1/events", json=make_event(), headers=h)
    real_mark = relay.mark_published
    monkeypatch.setattr(relay, "mark_published", lambda *a, **k: (_ for _ in ()).throw(SystemExit("crash")))
    with pytest.raises(SystemExit):
        relay.run_kafka_once(worker_eng, relay.make_producer(), "relay-crashing")
    monkeypatch.setattr(relay, "mark_published", real_mark)
    with system_tx(worker_eng) as c:
        c.execute(__import__("sqlalchemy").text("UPDATE outbox SET lease_expires_at = now() - interval '1 s'"))
    assert relay.run_kafka_once(worker_eng, relay.make_producer(), "relay-2") == 1  # republished
    outs = _drain(_loop(worker_eng, topics), 2)
    assert sorted(o.status for o in outs) == ["duplicate", "scored"]
    with tenant_tx(worker_eng, world["tenants"]["plant-a"]["id"]) as c:
        assert scalar(c, "SELECT count(*) FROM predictions") == 1


def test_f06_crash_after_db_commit_before_offset_commit(
    client: Any, world: dict[str, Any], worker_eng: Any, topics: dict[str, str]
) -> None:
    from qf_worker.relay import make_producer, run_kafka_once
    from qf_worker.scorer import handle

    client.post("/api/v1/events", json=make_event(), headers=login(client, "a_engineer"))
    run_kafka_once(worker_eng, make_producer(), "relay-t")
    loop = _loop(worker_eng, topics)
    msg = None
    end = time.monotonic() + 20
    while msg is None and time.monotonic() < end:
        m = loop.consumer.poll(0.5)
        msg = m if m is not None and not m.error() else None
    assert msg is not None
    assert handle(worker_eng, loop.producer, msg, "w1").status == "scored"
    loop.consumer.close()  # "crash": offset never committed
    assert _committed(topics) == 0
    outs = _drain(_loop(worker_eng, topics), 1)
    assert outs[0].status == "duplicate"
    assert _committed(topics) == 1
    with tenant_tx(worker_eng, world["tenants"]["plant-a"]["id"]) as c:
        assert scalar(c, "SELECT count(*) FROM predictions") == 1


def test_f08_malformed_record_goes_to_dlq_then_offset_advances(
    world: dict[str, Any], worker_eng: Any, topics: dict[str, str]
) -> None:
    from confluent_kafka import Producer

    p = Producer({"bootstrap.servers": BOOTSTRAP})
    p.produce(topics["topic"], key=b"x", value=b"{not json")
    p.produce(topics["topic"], key=b"y", value=json.dumps({"envelope_version": 1, "tenant_id": "bogus"}).encode())
    p.flush(10)
    outs = _drain(_loop(worker_eng, topics), 2)
    assert [o.status for o in outs] == ["quarantined", "quarantined"]
    dlq = _dlq_messages(topics, 2)
    assert {d["failure_type"] for d in dlq} == {"MALFORMED_RECORD", "SCHEMA_INVALID"}
    assert all("source" in d and d["schema_version"] == 1 for d in dlq)
    assert _committed(topics) == 2


def test_f09_dlq_unavailable_holds_source_offset(
    world: dict[str, Any], worker_eng: Any, topics: dict[str, str], monkeypatch: Any
) -> None:
    from confluent_kafka import Producer

    from qf_core.settings import get_settings
    from qf_worker.scorer import DlqUnavailable

    p = Producer({"bootstrap.servers": BOOTSTRAP})
    p.produce(topics["topic"], key=b"x", value=b"poison")
    p.flush(10)
    monkeypatch.setattr(get_settings(), "kafka_dlq_topic", f"qf.missing.{uuid.uuid4().hex[:6]}")  # auto-create off
    loop = _loop(worker_eng, topics, max_retries=1)
    with pytest.raises(DlqUnavailable):
        end = time.monotonic() + 40
        while time.monotonic() < end:
            loop.step(0.5)
    assert _committed(topics) == 0
    loop.consumer.close()
    monkeypatch.setattr(get_settings(), "kafka_dlq_topic", topics["dlq"])
    outs = _drain(_loop(worker_eng, topics), 1)
    assert outs[0].status == "quarantined" and _committed(topics) == 1


def test_f04_broker_unavailable_keeps_events_durable(
    client: Any, world: dict[str, Any], worker_eng: Any, topics: dict[str, str], monkeypatch: Any
) -> None:
    from confluent_kafka import Producer

    from qf_worker.relay import make_producer, run_kafka_once

    h = login(client, "a_engineer")
    for _ in range(5):
        assert client.post("/api/v1/events", json=make_event(), headers=h).status_code == 202
    dead = Producer({"bootstrap.servers": "127.0.0.1:1", "message.timeout.ms": 1500, "socket.timeout.ms": 1000})
    run_kafka_once(worker_eng, dead, "relay-dead")
    with system_tx(worker_eng) as c:
        assert scalar(c, "SELECT count(*) FROM outbox WHERE published_at IS NULL") == 5
        c.execute(__import__("sqlalchemy").text("UPDATE outbox SET lease_expires_at = now() - interval '1 s'"))
    ov = client.get("/api/v1/ops/overview", headers=h).json()
    assert ov["backlog"]["pending"] == 5
    assert run_kafka_once(worker_eng, make_producer(), "relay-back") == 5  # broker back: drains
    with system_tx(worker_eng) as c:
        assert scalar(c, "SELECT count(*) FROM outbox WHERE published_at IS NULL") == 0
    outs = _drain(_loop(worker_eng, topics), 5)
    assert [o.status for o in outs].count("scored") == 5


def test_partition_key_gives_per_device_ordering(
    client: Any, world: dict[str, Any], worker_eng: Any, topics: dict[str, str]
) -> None:
    from qf_worker.relay import make_producer, run_kafka_once

    h = login(client, "a_engineer")
    for _ in range(6):
        client.post("/api/v1/events", json=make_event(device_id="sim-device-0007"), headers=h)
    run_kafka_once(worker_eng, make_producer(), "relay-t")
    loop = _loop(worker_eng, topics)
    parts = set()
    end = time.monotonic() + 20
    while len(parts) == 0 or time.monotonic() < end:
        m = loop.consumer.poll(0.5)
        if m is None:
            if parts:
                break
            continue
        if not m.error():
            parts.add(m.partition())
    assert len(parts) == 1
    loop.consumer.close()
