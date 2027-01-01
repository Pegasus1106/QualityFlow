"""Non-destructive end-to-end smoke test against a running stack (make demo-smoke).

Exercises: login, health, valid event -> processed receipt, duplicate -> original receipt,
changed content -> 409, invalid -> 422 with details, viewer -> 403, other tenant -> 404,
and prints a reconciliation line. Exits non-zero on the first failed expectation.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

BASE = os.environ.get("QF_API_URL", "http://127.0.0.1:8000")
PASSWORD = os.environ.get("QF_DEMO_PASSWORD", "demo-password")


def call(method: str, path: str, body: Any = None, token: str | None = None) -> tuple[int, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{BASE}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def expect(cond: bool, what: str, detail: Any = None) -> None:
    print(("PASS " if cond else "FAIL ") + what)
    if not cond:
        if detail is not None:
            print(json.dumps(detail, indent=2, default=str)[:2000])
        sys.exit(1)


def token(user: str) -> str:
    s, b = call("POST", "/api/v1/sessions", {"username": user, "password": PASSWORD})
    expect(s == 201, f"login {user}", b)
    return b["token"]


def event(**over: Any) -> dict[str, Any]:
    e = {
        "schema_version": 1,
        "event_id": str(uuid.uuid4()),
        "device_id": "sim-device-0042",
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "features": {
            "type": "M",
            "air_temperature_k": 298.1,
            "process_temperature_k": 308.6,
            "rotational_speed_rpm": 1551,
            "torque_nm": 42.8,
            "tool_wear_min": 0,
        },
    }
    e.update(over)
    return e


def main() -> int:
    s, b = call("GET", "/health/ready")
    expect(s == 200 and b["status"] == "ready", "API ready", b)
    eng, view, other = token("engineer"), token("viewer"), token("other_engineer")
    ev = event()
    s, rec = call("POST", "/api/v1/events", ev, eng)
    expect(s == 202 and rec["status"] in ("accepted", "queued", "processed"), "event accepted with receipt", rec)
    print(
        f"     model {rec['model_version']['name']}:v{rec['model_version']['version']} gen {rec['policy_generation']} "
        f"cohort {rec['cohort']} trace {rec['trace_id']}"
    )
    deadline = time.time() + 30
    while time.time() < deadline:
        s, r = call("GET", f"/api/v1/receipts/{ev['event_id']}", token=eng)
        if r["status"] in ("processed", "intervention_required"):
            break
        time.sleep(0.5)
    expect(r["status"] == "processed", "receipt processed", r)
    print(f"     score {r['prediction']['score']:.4f} e2e {r['prediction']['e2e_latency_ms']:.0f} ms")
    s, dup = call("POST", "/api/v1/events", ev, eng)
    expect(
        s == 202 and dup["duplicate"] and dup["receipt_id"] == rec["receipt_id"], "duplicate returns original receipt"
    )
    changed = json.loads(json.dumps(ev))
    changed["features"]["torque_nm"] = 60.0
    s, b = call("POST", "/api/v1/events", changed, eng)
    expect(s == 409 and b["error"]["code"] == "IDEMPOTENCY_CONFLICT", "changed content under same ID is 409", b)
    bad = event(features={"type": "M", "air_temperature_k": 298.1})
    s, b = call("POST", "/api/v1/events", bad, eng)
    expect(s == 422 and b["error"]["details"], "invalid event rejected with details", b)
    s, b = call("POST", "/api/v1/events", event(), view)
    expect(s == 403, "viewer cannot submit", b)
    s, b = call("GET", f"/api/v1/receipts/{ev['event_id']}", token=other)
    expect(s == 404, "other tenant cannot read receipt", b)
    s, ov = call("GET", "/api/v1/ops/overview", token=eng)
    expect(s == 200, "overview available", ov)
    print(
        f"     reconciliation: events={ov['events_total']} receipts={ov['receipts']} dlq={ov['dlq_records']} "
        f"backlog={ov['backlog']['pending']} delivery={ov['delivery_mode']}"
    )
    print("SMOKE OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
