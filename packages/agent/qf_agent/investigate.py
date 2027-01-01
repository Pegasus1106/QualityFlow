from __future__ import annotations

from typing import Any

from sqlalchemy import Engine

from qf_core.auth import Principal
from qf_core.settings import get_settings

from .backends import DbBackend
from .providers.fixture import FixtureProvider
from .tools import ToolBackend, ToolRunner


def check_citations(result: dict[str, Any], runner: ToolRunner) -> list[str]:
    """Return problems: cited evidence IDs that no tool produced, or claims without evidence."""
    problems = []
    for section in ("observations", "hypotheses", "proposed_next_steps"):
        for item in result.get(section, []) or []:
            ids = item.get("evidence_ids") or []
            if section != "proposed_next_steps" and not ids:
                problems.append(f"{section}: uncited claim '{str(item.get('text'))[:60]}'")
            for eid in ids:
                if eid not in runner.results:
                    problems.append(f"{section}: unknown evidence id {eid}")
    return problems


def run_with_backend(backend: ToolBackend, incident_id: str, provider: Any | None = None) -> dict[str, Any]:
    runner = ToolRunner(backend)
    prov = provider or FixtureProvider()
    result = prov.investigate(runner, incident_id)
    result["tool_calls"] = runner.calls
    result["denied_tool_calls"] = runner.denied
    result["evidence"] = {k: v.as_dict() for k, v in runner.results.items()}
    result["citation_problems"] = check_citations(result, runner)
    return result


def run_investigation(
    engine: Engine, principal: Principal, incident_id: str, investigation_id: str | None = None
) -> dict[str, Any]:
    s = get_settings()
    backend = DbBackend(engine, principal)
    provider: Any
    if s.paid_llm_enabled:
        from .providers.bedrock import BedrockProvider

        provider = BedrockProvider(engine, str(principal.tenant_id), investigation_id)
    else:
        provider = FixtureProvider()
    return run_with_backend(backend, incident_id, provider)
