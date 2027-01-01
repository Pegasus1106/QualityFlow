"""Scripted rehearsal of the core demo through the public API (make demo-walkthrough).

ingest -> compare -> propose canary -> approve -> execute -> inject labeled demo fault ->
detector opens incident -> bounded investigation drafts rollback -> stale approval rejected ->
submit/approve/execute rollback -> new events route to champion; past assignments unchanged.
Writes docs/evidence/walkthrough-latest.json. Demo tenant only.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from typing import Any

from demo.smoke import call, expect, token

T0 = time.time()
timeline: list[dict[str, Any]] = []


def note(step: str, **kw: Any) -> None:
    entry = {"t_s": round(time.time() - T0, 1), "step": step, **kw}
    timeline.append(entry)
    print(json.dumps(entry, default=str))


def ev(device: int) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "event_id": str(uuid.uuid4()),
        "device_id": f"sim-device-{device:04d}",
        "observed_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "features": {
            "type": "LMH"[device % 3],
            "air_temperature_k": 299.0,
            "process_temperature_k": 309.5,
            "rotational_speed_rpm": 1450 + device,
            "torque_nm": 35 + device % 30,
            "tool_wear_min": device % 220,
        },
    }


def wait(fn: Any, what: str, timeout: float = 90, every: float = 1.0) -> Any:
    end = time.time() + timeout
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(every)
    expect(False, f"timed out waiting for {what}")


def main() -> int:
    eng, adm = token("engineer"), token("admin")
    models = call("GET", "/api/v1/models", token=eng)[1]["items"]
    by = {m["name"]: m for m in models}
    expect("logreg" in by and "hgb" in by, "seeded baseline and candidate present")
    pol = call("GET", "/api/v1/release-policies/current", token=eng)[1]
    expect(pol["candidate_version_id"] is None, "rehearsal starts without an active candidate (else: make demo-reset)")
    cmp = call("GET", f"/api/v1/comparisons?baseline={by['logreg']['id']}&candidate={by['hgb']['id']}", token=eng)[1]
    note(
        "compared",
        baseline=cmp["baseline"]["evaluation"]["verdict"],
        candidate=cmp["candidate"]["evaluation"]["verdict"],
        candidate_pr_auc=cmp["candidate"]["evaluation"]["report"]["pr_auc"],
        baseline_pr_auc=cmp["baseline"]["evaluation"]["report"]["pr_auc"],
    )

    def propose(body: dict[str, Any]) -> dict[str, Any]:
        from urllib.request import Request, urlopen

        from demo.smoke import BASE

        r = Request(f"{BASE}/api/v1/release-proposals", data=json.dumps(body).encode(), method="POST")
        r.add_header("Content-Type", "application/json")
        r.add_header("Authorization", f"Bearer {eng}")
        r.add_header("Idempotency-Key", f"walk-{uuid.uuid4()}")
        with urlopen(r, timeout=20) as resp:
            return json.loads(resp.read())

    canary = propose(
        {
            "action_type": "release_change",
            "candidate_version_id": by["hgb"]["id"],
            "candidate_percent": 10,
            "reason": "Canary hgb:v1 at 10% after passing validation gates",
        }
    )
    note("canary proposed", proposal=canary["id"], digest=canary["content_digest"][:16])
    # A second, competing proposal bound to the same generation: will become stale.
    competing = propose(
        {
            "action_type": "release_change",
            "candidate_version_id": by["hgb"]["id"],
            "candidate_percent": 10,
            "reason": "Duplicate request from another engineer",
            "ttl_minutes": 60,
        }
    )
    for p in (canary, competing):
        s, _ = call(
            "POST",
            "/api/v1/approvals",
            {"proposal_id": p["id"], "content_digest": p["content_digest"], "decision": "approved"},
            adm,
        )
        expect(s == 201, "approval recorded")
    s, res = call("POST", f"/api/v1/actions/{canary['id']}/execute", token=adm)
    expect(s == 200, "canary executed", res)
    note("canary active", generation=res["generation"])
    s, again = call("POST", f"/api/v1/actions/{canary['id']}/execute", token=adm)
    expect(again["idempotent_replay"], "re-execute returns existing result")
    s, stale = call("POST", f"/api/v1/actions/{competing['id']}/execute", token=adm)
    expect(s == 409 and stale["error"]["code"] == "STALE_APPROVAL", "competing approval rejected as stale", stale)
    note("stale approval rejected", message=stale["error"]["message"])

    before = []
    for i in range(300):
        s, r = call("POST", "/api/v1/events", ev(i), eng)
        before.append(r)
    cohorts = [r["cohort"] for r in before]
    note("traffic before fault", events=len(before), candidate=cohorts.count("candidate"))

    s, _ = call(
        "POST", "/api/v1/demo/faults", {"model_version_id": by["hgb"]["id"], "latency_ms": 700, "error_rate": 0.3}, adm
    )
    expect(s == 201, "labeled demo fault injected on candidate")
    note("DEMO FAULT injected", latency_ms=700, error_rate=0.3)
    for i in range(300, 700):
        call("POST", "/api/v1/events", ev(i % 400), eng)

    inc = wait(
        lambda: next(
            (
                i
                for i in call("GET", "/api/v1/incidents", token=eng)[1]["items"]
                if i["kind"] == "candidate_regression" and i["status"] == "open"
            ),
            None,
        ),
        "detector incident",
        timeout=180,
        every=3,
    )
    note("incident opened by detector", incident=inc["id"], title=inc["title"])
    s, inv = call("POST", f"/api/v1/incidents/{inc['id']}/investigations", token=eng)
    inv_id = inv["investigation_id"]
    done = wait(
        lambda: (lambda x: x if x["status"] in ("succeeded", "failed") else None)(
            call("GET", f"/api/v1/investigations/{inv_id}", token=eng)[1]
        ),
        "investigation",
        timeout=60,
    )
    r = done["result"]
    note(
        "investigation",
        provider=r["provider"],
        is_fixture=r["is_fixture"],
        summary=r["summary"],
        tools=[c["tool"] for c in r["tool_calls"]],
        denied=len(r["denied_tool_calls"]),
        missing=r["missing_evidence"],
    )
    draft_id = next(s_["proposal_id"] for s_ in r["proposed_next_steps"] if s_.get("proposal_id"))
    s, sub = call("POST", f"/api/v1/release-proposals/{draft_id}/submit", token=eng)
    s, _ = call(
        "POST",
        "/api/v1/approvals",
        {"proposal_id": draft_id, "content_digest": sub["content_digest"], "decision": "approved"},
        adm,
    )
    s, rb = call("POST", f"/api/v1/actions/{draft_id}/execute", token=adm)
    expect(s == 200 and rb["snapshot"]["candidate"] is None, "rollback executed", rb)
    note("rollback active", generation=rb["generation"])
    call("DELETE", f"/api/v1/demo/faults/{by['hgb']['id']}", token=adm)

    after = [call("POST", "/api/v1/events", ev(i), eng)[1] for i in range(50)]
    expect(
        all(
            a["model_version"]["id"] == by["logreg"]["id"] and a["policy_generation"] == rb["generation"] for a in after
        ),
        "new events route to champion under the new generation",
    )
    old = call("GET", f"/api/v1/receipts/{before[cohorts.index('candidate')]['event_id']}", token=eng)[1]
    expect(
        old["model_version"]["id"] == by["hgb"]["id"] and old["policy_generation"] == res["generation"],
        "past candidate assignment preserved",
    )
    note("recovered", new_events=len(after), preserved_assignment=old["receipt_id"])
    ov = call("GET", "/api/v1/ops/overview", token=eng)[1]
    note("overview", receipts=ov["receipts"], dlq=ov["dlq_records"], backlog=ov["backlog"]["pending"])
    os.makedirs("docs/evidence", exist_ok=True)
    with open("docs/evidence/walkthrough-latest.json", "w") as fh:
        json.dump(
            {"measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "timeline": timeline},
            fh,
            indent=2,
            default=str,
        )
    print("WALKTHROUGH OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
