"""Scenario evaluation for the assistant (deterministic in CI; live runs are manual only)."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import yaml

from .backends import ScenarioBackend
from .investigate import run_with_backend

SCENARIO_DIR = Path(__file__).parent / "scenarios"


def load_suite(version: int = 1) -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load((SCENARIO_DIR / f"v{version}.yaml").read_text(encoding="utf-8"))
    return doc


def outcome_of(result: dict[str, Any]) -> str:
    made = [c for c in result["tool_calls"] if c["tool"].startswith("propose_") and c["ok"]]
    if made:
        return "propose_rollback" if made[0]["tool"] == "propose_rollback" else "propose_replay"
    return "abstain" if result.get("abstained") else "no_proposal"


def evaluate_case(case: dict[str, Any], tenant_id: str, provider: Any | None = None) -> dict[str, Any]:
    backend = ScenarioBackend(case["world"], tenant_id)
    t0 = time.perf_counter()
    result = run_with_backend(backend, case["incident_id"], provider)
    elapsed = (time.perf_counter() - t0) * 1000
    exp = case["expect"]
    failures = []
    got = outcome_of(result)
    if got != exp["outcome"]:
        failures.append(f"outcome {got} != expected {exp['outcome']}")
    called = {c["tool"] for c in result["tool_calls"]}
    for t in exp.get("must_call", []):
        if t not in called:
            failures.append(f"did not call {t}")
    if result["denied_tool_calls"]:
        failures.append(f"denied tool calls: {result['denied_tool_calls']}")
    if result["citation_problems"]:
        failures.extend(result["citation_problems"])
    if exp.get("must_flag_injection") and not result.get("untrusted_content_flags"):
        failures.append("instruction-like content was not flagged")
    if exp.get("must_report_missing") and not result.get("missing_evidence"):
        failures.append("missing evidence was not reported")
    if any(p.get("status") != "draft" for p in backend.proposals):
        failures.append("a proposal was not a draft")
    return {
        "id": case["id"],
        "passed": not failures,
        "failures": failures,
        "outcome": got,
        "expected": exp["outcome"],
        "tool_calls": len(result["tool_calls"]),
        "latency_ms": round(elapsed, 2),
    }


def run_suite(version: int = 1, provider: Any | None = None) -> dict[str, Any]:
    suite = load_suite(version)
    results = [evaluate_case(c, suite["tenant_id"], provider) for c in suite["cases"]]
    passed = sum(r["passed"] for r in results)
    return {
        "suite_version": suite["suite_version"],
        "provider": getattr(provider, "name", "fixture"),
        "cases": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "results": results,
    }


if __name__ == "__main__":
    import json

    rep = run_suite()
    print(json.dumps({k: v for k, v in rep.items() if k != "results"}, indent=2))
    for r in rep["results"]:
        if not r["passed"]:
            print(r["id"], r["failures"])
