"""Measured ingestion workload (make benchmark). Offered/accepted/rejected/processed are counted separately.

Open-loop: events are offered at a fixed rate by a thread pool regardless of response time, so
queueing shows up as latency rather than silently lowering the offered rate. After offering, the
tool waits for processing to drain and reports end-to-end latency from the server's own
acceptance -> persisted-prediction timestamps (never the simulated observed_at clock).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import threading
import time
import urllib.error
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor

BASE = os.environ.get("QF_API_URL", "http://127.0.0.1:8000")


def req(method: str, path: str, body: object | None, token: str | None) -> tuple[int, dict]:
    r = urllib.request.Request(
        f"{BASE}{path}", data=json.dumps(body).encode() if body is not None else None, method=method
    )
    r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def pct(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, round(p / 100 * (len(xs) - 1)))]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=10)
    ap.add_argument("--duration", type=int, default=60)
    ap.add_argument("--concurrency", type=int, default=20)
    ap.add_argument("--devices", type=int, default=50)
    ap.add_argument("--out", default="docs/evidence/benchmark-latest.json")
    a = ap.parse_args()
    _, s = req(
        "POST",
        "/api/v1/sessions",
        {"username": "engineer", "password": os.environ.get("QF_DEMO_PASSWORD", "demo-password")},
        None,
    )
    tok = s["token"]
    results: list[tuple[int, float, str, str | None]] = []
    lock = threading.Lock()

    def one(i: int) -> None:
        eid = str(uuid.uuid4())
        ev = {
            "schema_version": 1,
            "event_id": eid,
            "device_id": f"sim-device-{i % a.devices:04d}",
            "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "features": {
                "type": "LMH"[i % 3],
                "air_temperature_k": 298 + (i % 7) * 0.5,
                "process_temperature_k": 308 + (i % 5) * 0.4,
                "rotational_speed_rpm": 1400 + (i % 30) * 10,
                "torque_nm": 30 + (i % 40),
                "tool_wear_min": i % 240,
            },
        }
        t0 = time.perf_counter()
        st, body = req("POST", "/api/v1/events", ev, tok)
        dt = (time.perf_counter() - t0) * 1000
        with lock:
            results.append((st, dt, eid, (body.get("error") or {}).get("code")))

    total = int(a.rate * a.duration)
    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=a.concurrency) as pool:
        for i in range(total):
            target = start + i / a.rate
            delay = target - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            pool.submit(one, i)
    offered_s = time.perf_counter() - start
    accepted = [r for r in results if r[0] == 202]
    rejected: dict[str, int] = {}
    for r in results:
        if r[0] != 202:
            rejected[r[3] or str(r[0])] = rejected.get(r[3] or str(r[0]), 0) + 1
    # Wait for drain, then sample receipts for end-to-end latency.
    drain_start = time.perf_counter()
    e2e: list[float] = []
    pending = {r[2] for r in accepted}
    deadline = time.perf_counter() + max(60, a.duration)
    failed = 0
    sample = list(pending)
    while sample and time.perf_counter() < deadline:
        nxt = []
        for eid in sample:
            _st, rec = req("GET", f"/api/v1/receipts/{eid}", None, tok)
            if rec.get("status") == "processed":
                e2e.append(rec["prediction"]["e2e_latency_ms"])
            elif rec.get("status") == "intervention_required":
                failed += 1
            else:
                nxt.append(eid)
        sample = nxt
        if sample:
            time.sleep(1)
    _, ov = req("GET", "/api/v1/ops/overview", None, tok)
    lat = [r[1] for r in accepted]
    report = {
        "workload": {
            "offered_rate_per_s": a.rate,
            "duration_s": a.duration,
            "concurrency": a.concurrency,
            "offered": total,
            "actual_offer_seconds": round(offered_s, 2),
            "event_bytes_approx": 330,
        },
        "host": {
            "platform": platform.platform(),
            "python": platform.python_version(),
            "note": "Client and stack on the same Docker host; record Docker CPU/memory limits alongside.",
        },
        "accepted": len(accepted),
        "rejected": rejected,
        "processed": len(e2e),
        "intervention_required": failed,
        "outstanding_after_wait": len(sample),
        "drain_wait_s": round(time.perf_counter() - drain_start, 1),
        "api_acceptance_ms": {
            "p50": pct(lat, 50),
            "p95": pct(lat, 95),
            "p99": pct(lat, 99),
            "mean": statistics.fmean(lat) if lat else None,
        },
        "end_to_end_ms": {
            "p50": pct(e2e, 50),
            "p95": pct(e2e, 95),
            "p99": pct(e2e, 99),
            "max": max(e2e) if e2e else None,
        },
        "delivery_mode": ov.get("delivery_mode"),
        "backlog_after": ov.get("backlog"),
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "w") as fh:
        json.dump(report, fh, indent=2)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
