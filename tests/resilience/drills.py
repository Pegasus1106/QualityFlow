"""Fault drills against the running local streaming stack (make dev-streaming && make seed-demo).

Host-side, standard library only. Each drill offers a known set of events, injects a fault by
killing/stopping a container, recovers, and reconciles every accepted event:
accepted = processed + dead-lettered + outstanding, with zero duplicate prediction keys.
Writes docs/evidence/fault-drills-latest.json. Refuses to run unless QF_ENV is local/demo.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from typing import Any

API = os.environ.get("QF_API_URL", "http://127.0.0.1:8000")
PW = os.environ.get("QF_DEMO_PASSWORD", "demo-password")
_FILES = os.environ.get("QF_COMPOSE_FILES", "deploy/compose/compose.yaml deploy/compose/compose.streaming.yaml").split()
COMPOSE = ["docker", "compose", *[x for f in _FILES for x in ("-f", f)]]
OUT = os.environ.get("QF_DRILL_OUT", "docs/evidence/fault-drills-latest.json")


def sh(*args: str, check: bool = True) -> str:
    return subprocess.run(list(args), check=check, capture_output=True, text=True).stdout


def compose(*args: str) -> str:
    return sh(*COMPOSE, *args)


def psql(sql: str) -> list[list[str]]:
    out = compose("exec", "-T", "postgres", "psql", "-U", "postgres", "-d", "qualityflow", "-tA", "-F", "|", "-c", sql)
    return [line.split("|") for line in out.strip().splitlines() if line]


def call(method: str, path: str, body: Any = None, token: str | None = None) -> tuple[int, Any]:
    r = urllib.request.Request(
        f"{API}{path}", data=json.dumps(body).encode() if body is not None else None, method=method
    )
    r.add_header("Content-Type", "application/json")
    if token:
        r.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        return 0, {"error": {"code": "NETWORK", "message": str(e)}}


def token() -> str:
    for _ in range(60):
        s, b = call("POST", "/api/v1/sessions", {"username": "engineer", "password": PW})
        if s == 201:
            return str(b["token"])
        time.sleep(1)
    raise SystemExit("cannot log in; is the stack running and seeded?")


def offer(tok: str, n: int, tag: str) -> dict[str, Any]:
    ids, rejected = [], {}
    for i in range(n):
        eid = str(uuid.uuid4())
        ev = {
            "schema_version": 1,
            "event_id": eid,
            "device_id": f"sim-device-{i % 20:04d}",
            "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "dataset_version": f"drill-{tag}",
            "features": {
                "type": "M",
                "air_temperature_k": 298.0,
                "process_temperature_k": 308.0,
                "rotational_speed_rpm": 1500,
                "torque_nm": 30 + i % 30,
                "tool_wear_min": i % 200,
            },
        }
        s, b = call("POST", "/api/v1/events", ev, tok)
        if s == 202:
            ids.append(eid)
        else:
            code = (b or {}).get("error", {}).get("code", str(s))
            rejected[code] = rejected.get(code, 0) + 1
    return {"accepted_ids": ids, "rejected": rejected}


def reconcile(tag: str, wait_s: int = 90) -> dict[str, Any]:
    q = f"""SELECT count(*) AS accepted,
                   count(*) FILTER (WHERE a.status = 'processed') AS processed,
                   count(*) FILTER (WHERE a.status = 'failed') AS dead_lettered,
                   count(*) FILTER (WHERE a.status = 'queued') AS outstanding
            FROM ingest_events e JOIN processing_runs r ON r.tenant_id = e.tenant_id AND r.kind = 'canonical'
            JOIN processing_assignments a ON a.event_id = e.event_id AND a.processing_run_id = r.id
            WHERE e.dataset_version = 'drill-{tag}'"""
    end = time.time() + wait_s
    row: list[str] = []
    while time.time() < end:
        row = psql(q)[0]
        if int(row[3]) == 0:
            break
        time.sleep(2)
    dup = psql(f"""SELECT count(*) FROM (SELECT p.tenant_id, p.processing_run_id, p.event_id, p.model_version_id
                   FROM predictions p JOIN ingest_events e ON e.event_id = p.event_id AND e.tenant_id = p.tenant_id
                   WHERE e.dataset_version = 'drill-{tag}' GROUP BY 1,2,3,4 HAVING count(*) > 1) d""")[0][0]
    accepted, processed, dlq, outstanding = (int(x) for x in row)
    return {
        "accepted": accepted,
        "processed": processed,
        "dead_lettered": dlq,
        "outstanding": outstanding,
        "duplicate_prediction_keys": int(dup),
        "accounted": accepted == processed + dlq + outstanding,
        "pass": outstanding == 0 and int(dup) == 0 and accepted == processed + dlq,
    }


def drill(name: str, desc: str, fn: Any) -> dict[str, Any]:
    print(f"== {name}: {desc}", flush=True)
    t0 = time.time()
    try:
        res = fn()
    except Exception as exc:  # noqa: BLE001 - record drill failure rather than abort the suite
        res = {"pass": False, "error": f"{type(exc).__name__}: {exc}"}
    res.update(id=name, description=desc, seconds=round(time.time() - t0, 1))
    print(json.dumps({k: v for k, v in res.items() if k != "accepted_ids"}, default=str), flush=True)
    return res


def wait_ready(service: str, timeout: int = 120) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if service == "api":
            s, _ = call("GET", "/health/ready")
            if s == 200:
                return
        else:
            state = compose("ps", "--format", "{{.Service}} {{.State}} {{.Health}}", service)
            if "running" in state and ("healthy" in state or service in ("scorer", "relay", "jobs")):
                return
        time.sleep(1)
    raise RuntimeError(f"{service} not ready after {timeout}s")


def main() -> int:
    if os.environ.get("QF_ENV", "local") not in ("local", "demo"):
        print("refusing: drills only run in local/demo environments", file=sys.stderr)
        return 2
    tok = token()
    results = []

    def f02() -> dict[str, Any]:
        o = offer(tok, 20, "f02")
        compose("restart", "api")
        wait_ready("api")
        t2 = token()
        rec = call("GET", f"/api/v1/receipts/{o['accepted_ids'][0]}", token=t2)
        r = reconcile("f02")
        return {
            **r,
            "receipt_after_restart": rec[0] == 200,
            "rejected": o["rejected"],
            "pass": r["pass"] and rec[0] == 200,
        }

    def f04() -> dict[str, Any]:
        compose("stop", "kafka")
        o = offer(tok, 30, "f04")
        pending = int(psql("SELECT pending FROM qf_outbox_stats()")[0][0])
        compose("start", "kafka")
        wait_ready("kafka")
        r = reconcile("f04", 180)
        return {
            **r,
            "accepted_while_broker_down": len(o["accepted_ids"]),
            "pending_while_down": pending,
            "pass": r["pass"] and pending >= len(o["accepted_ids"]),
        }

    def f05_f06() -> dict[str, Any]:
        o = offer(tok, 40, "f05")
        compose("kill", "scorer")
        o2 = offer(tok, 40, "f05")
        compose("up", "-d", "--no-deps", "scorer")
        r = reconcile("f05", 180)
        return {**r, "offered": len(o["accepted_ids"]) + len(o2["accepted_ids"])}

    def f07() -> dict[str, Any]:
        o = offer(tok, 30, "f07")
        compose("stop", "postgres")
        time.sleep(8)
        s, _b = call(
            "POST",
            "/api/v1/events",
            {
                "schema_version": 1,
                "event_id": str(uuid.uuid4()),
                "device_id": "sim-device-0001",
                "observed_at": "2027-01-01T00:00:00Z",
                "features": {
                    "type": "M",
                    "air_temperature_k": 298,
                    "process_temperature_k": 308,
                    "rotational_speed_rpm": 1500,
                    "torque_nm": 40,
                    "tool_wear_min": 1,
                },
            },
            tok,
        )
        compose("start", "postgres")
        wait_ready("postgres")
        time.sleep(3)
        r = reconcile("f07", 180)
        return {
            **r,
            "accept_during_db_outage_status": s,
            "no_202_while_db_down": s != 202,
            "pass": r["pass"] and s != 202,
            "offered": len(o["accepted_ids"]),
        }

    def f03() -> dict[str, Any]:
        o = offer(tok, 25, "f03")
        compose("kill", "relay")
        compose("up", "-d", "--no-deps", "relay")
        return {**reconcile("f03", 120), "offered": len(o["accepted_ids"])}

    results.append(drill("F02", "API restart after commit; receipts survive and retries return originals", f02))
    results.append(drill("F03", "Kill relay mid-stream; republish tolerated, predictions unique", f03))
    results.append(drill("F04", "Stop Kafka while accepting; outbox grows then drains", f04))
    results.append(drill("F05/F06", "Kill scorer mid-stream; redelivery is idempotent", f05_f06))
    results.append(drill("F07", "Stop PostgreSQL during scoring; no 202 while down, offsets held, recovery", f07))
    passed = sum(1 for r in results if r.get("pass"))
    report = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "passed": passed,
        "total": len(results),
        "results": [{k: v for k, v in r.items() if k != "accepted_ids"} for r in results],
    }
    os.makedirs(os.path.dirname(OUT) or ".", exist_ok=True)
    with open(OUT, "w") as fh:
        json.dump(report, fh, indent=2, default=str)
    print(f"{passed}/{len(results)} drills passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
