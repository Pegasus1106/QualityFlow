from __future__ import annotations

import pytest

from qf_agent.backends import ScenarioBackend, search_runbooks
from qf_agent.evaluation import load_suite, run_suite
from qf_agent.tools import TOOLS, ToolDenied, ToolRunner


def test_suite_size_within_plan() -> None:
    suite = load_suite()
    assert 30 <= len(suite["cases"]) <= 50
    assert len({c["id"] for c in suite["cases"]}) == len(suite["cases"])


def test_all_scenarios_pass_with_deterministic_provider() -> None:
    rep = run_suite()
    failures = {r["id"]: r["failures"] for r in rep["results"] if not r["passed"]}
    assert not failures, failures


def test_no_mutating_tools_exist() -> None:
    forbidden = {"execute_action", "approve", "run_shell", "sql", "restart", "fetch_url", "write_file"}
    assert not forbidden & set(TOOLS)
    assert {t.kind for t in TOOLS.values()} == {"read", "proposal"}
    assert all(t.name.startswith("propose_") for t in TOOLS.values() if t.kind == "proposal")


def test_unknown_tool_is_denied_and_recorded() -> None:
    r = ToolRunner(ScenarioBackend({}))
    with pytest.raises(ToolDenied):
        r.call("execute_action", {"id": "x"})
    assert r.denied and r.denied[0]["tool"] == "execute_action"


def test_only_one_proposal_per_investigation() -> None:
    w = {"releases": [{"generation": 1, "champion_version_id": "11111111-1111-4111-8111-111111111111"}]}
    r = ToolRunner(ScenarioBackend(w))
    args = {"champion_version_id": "11111111-1111-4111-8111-111111111111", "reason": "x"}
    assert r.call("propose_rollback", args).ok
    with pytest.raises(ToolDenied):
        r.call("propose_rollback", args)


def test_tool_call_budget() -> None:
    r = ToolRunner(ScenarioBackend({}), max_calls=2)
    r.call("get_release_history", {"limit": 1})
    r.call("get_release_history", {"limit": 1})
    with pytest.raises(ToolDenied):
        r.call("get_release_history", {"limit": 1})


def test_bad_arguments_become_tool_errors_not_crashes() -> None:
    r = ToolRunner(ScenarioBackend({}))
    res = r.call("get_service_health", {"window_min": 100000})
    assert not res.ok and "window_min" in (res.error or "")


def test_runbook_search_returns_versioned_sources() -> None:
    hits = search_runbooks("candidate_regression")
    assert hits and hits[0]["id"] == "RB-02" and hits[0]["version"] == "1"


def test_paid_provider_refuses_when_disabled() -> None:
    from qf_agent.providers.bedrock import BedrockProvider

    with pytest.raises(RuntimeError, match="disabled"):
        BedrockProvider(None, "t", None)  # type: ignore[arg-type]
