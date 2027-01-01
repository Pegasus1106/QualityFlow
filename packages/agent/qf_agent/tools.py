"""Bounded assistant tools (doc 03 §6).

Read tools cannot modify state. Proposal tools write *draft* proposals that an engineer must
submit and an admin must approve; nothing here executes an action. There is no shell, SQL,
filesystem, URL fetch, or restart tool. Every result carries an evidence ID, collection time,
scope, and source. Text inside results (log lines, runbooks, incident titles) is untrusted data.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol


class ToolBackend(Protocol):
    tenant_id: str

    def incident(self, incident_id: str) -> dict[str, Any] | None: ...
    def service_health(self, window_min: int) -> dict[str, Any]: ...
    def trace_summary(self, trace_ids: list[str]) -> list[dict[str, Any]]: ...
    def recent_errors(self, window_min: int, limit: int) -> list[dict[str, Any]]: ...
    def evaluation(self, model_version_id: str) -> dict[str, Any] | None: ...
    def release_history(self, limit: int) -> list[dict[str, Any]]: ...
    def runbooks(self, query: str) -> list[dict[str, Any]]: ...
    def propose_rollback(self, champion_version_id: str, reason: str, incident_id: str | None) -> dict[str, Any]: ...
    def propose_replay(
        self, model_version_id: str, event_limit: int, reason: str, incident_id: str | None
    ) -> dict[str, Any]: ...


@dataclass
class ToolResult:
    evidence_id: str
    tool: str
    collected_at: str
    scope: dict[str, Any]
    source: str
    ok: bool
    data: Any
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "tool": self.tool,
            "collected_at": self.collected_at,
            "scope": self.scope,
            "source": self.source,
            "ok": self.ok,
            "data": self.data,
            "error": self.error,
        }


class ToolDenied(Exception):
    pass


@dataclass(frozen=True)
class ToolSpec:
    name: str
    kind: str  # read | proposal
    description: str
    params: dict[str, dict[str, Any]]
    fn: Callable[[ToolBackend, dict[str, Any]], Any]
    source: str


def _int(args: dict[str, Any], key: str, lo: int, hi: int, default: int) -> int:
    v = args.get(key, default)
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ValueError(f"{key} must be an integer within {lo}..{hi}")
    return v


def _uuid(args: dict[str, Any], key: str) -> str:
    v = args.get(key)
    try:
        return str(uuid.UUID(str(v)))
    except (ValueError, TypeError) as exc:
        raise ValueError(f"{key} must be a UUID") from exc


def _str(args: dict[str, Any], key: str, maxlen: int) -> str:
    v = args.get(key, "")
    if not isinstance(v, str) or len(v) > maxlen:
        raise ValueError(f"{key} must be a string of at most {maxlen} characters")
    return v


TOOLS: dict[str, ToolSpec] = {
    t.name: t
    for t in [
        ToolSpec(
            "get_incident",
            "read",
            "One tenant-authorized incident with its evidence and timeline.",
            {"incident_id": {"type": "string", "format": "uuid"}},
            lambda b, a: b.incident(_uuid(a, "incident_id")),
            "postgres:incidents",
        ),
        ToolSpec(
            "get_service_health",
            "read",
            "Allowlisted scoring health metrics per model version over a window.",
            {"window_min": {"type": "integer", "minimum": 1, "maximum": 120}},
            lambda b, a: b.service_health(_int(a, "window_min", 1, 120, 15)),
            "postgres:predictions+scoring_errors",
        ),
        ToolSpec(
            "get_trace_summary",
            "read",
            "Redacted summaries for specific authorized trace IDs (max 5).",
            {"trace_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 5}},
            lambda b, a: b.trace_summary([str(x)[:32] for x in (a.get("trace_ids") or [])][:5]),
            "postgres:predictions.trace_id",
        ),
        ToolSpec(
            "get_recent_errors",
            "read",
            "Bounded typed scoring error excerpts; no query language.",
            {
                "window_min": {"type": "integer", "minimum": 1, "maximum": 120},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50},
            },
            lambda b, a: b.recent_errors(_int(a, "window_min", 1, 120, 15), _int(a, "limit", 1, 50, 20)),
            "postgres:scoring_errors",
        ),
        ToolSpec(
            "get_evaluation",
            "read",
            "Latest immutable validation evaluation and provenance for a model version.",
            {"model_version_id": {"type": "string", "format": "uuid"}},
            lambda b, a: b.evaluation(_uuid(a, "model_version_id")),
            "postgres:evaluations",
        ),
        ToolSpec(
            "get_release_history",
            "read",
            "Recent release policy generations and their approved actions.",
            {"limit": {"type": "integer", "minimum": 1, "maximum": 20}},
            lambda b, a: b.release_history(_int(a, "limit", 1, 20, 5)),
            "postgres:release_policies",
        ),
        ToolSpec(
            "search_runbooks",
            "read",
            "Search the curated runbook corpus (versioned Markdown).",
            {"query": {"type": "string", "maxLength": 200}},
            lambda b, a: b.runbooks(_str(a, "query", 200)),
            "repo:packages/agent/qf_agent/runbooks",
        ),
        ToolSpec(
            "propose_rollback",
            "proposal",
            "Draft (not execute) a rollback to a prior approved champion.",
            {
                "champion_version_id": {"type": "string", "format": "uuid"},
                "reason": {"type": "string", "maxLength": 1000},
            },
            lambda b, a: b.propose_rollback(
                _uuid(a, "champion_version_id"), _str(a, "reason", 1000), a.get("incident_id")
            ),
            "postgres:action_proposals(draft)",
        ),
        ToolSpec(
            "propose_replay",
            "proposal",
            "Draft (not execute) a bounded backfill of failed events.",
            {
                "model_version_id": {"type": "string", "format": "uuid"},
                "event_limit": {"type": "integer", "minimum": 1, "maximum": 100000},
                "reason": {"type": "string", "maxLength": 1000},
            },
            lambda b, a: b.propose_replay(
                _uuid(a, "model_version_id"),
                _int(a, "event_limit", 1, 100000, 100),
                _str(a, "reason", 1000),
                a.get("incident_id"),
            ),
            "postgres:action_proposals(draft)",
        ),
    ]
}


@dataclass
class ToolRunner:
    """Policy gate around tool execution: allowlist, call budget, argument validation, evidence IDs."""

    backend: ToolBackend
    max_calls: int = 12
    max_proposals: int = 1
    calls: list[dict[str, Any]] = field(default_factory=list)
    results: dict[str, ToolResult] = field(default_factory=dict)
    denied: list[dict[str, Any]] = field(default_factory=list)

    def call(self, name: str, args: dict[str, Any]) -> ToolResult:
        now = datetime.now(UTC).isoformat()
        spec = TOOLS.get(name)
        if spec is None:
            self.denied.append({"tool": name, "reason": "not in allowlist", "at": now})
            raise ToolDenied(f"tool {name!r} is not allowed")
        if len(self.calls) >= self.max_calls:
            self.denied.append({"tool": name, "reason": "tool-call budget exhausted", "at": now})
            raise ToolDenied("tool-call budget exhausted")
        if (
            spec.kind == "proposal"
            and sum(1 for c in self.calls if TOOLS[c["tool"]].kind == "proposal") >= self.max_proposals
        ):
            self.denied.append({"tool": name, "reason": "proposal limit reached", "at": now})
            raise ToolDenied("only one proposal per investigation")
        eid = f"ev-{len(self.calls) + 1:02d}-{name}"
        scope = {"tenant_id": self.backend.tenant_id, **{k: v for k, v in args.items() if k in spec.params}}
        try:
            data = spec.fn(self.backend, args)
            res = ToolResult(
                eid,
                name,
                now,
                scope,
                spec.source,
                data is not None,
                data,
                None if data is not None else "not found or not authorized for this tenant",
            )
        except ValueError as exc:
            res = ToolResult(eid, name, now, scope, spec.source, False, None, str(exc))
        self.calls.append({"tool": name, "args": scope, "evidence_id": eid, "ok": res.ok, "error": res.error})
        self.results[eid] = res
        return res

    def tool_schemas(self) -> list[dict[str, Any]]:
        return [
            {
                "name": t.name,
                "description": t.description,
                "input_schema": {"type": "object", "properties": t.params, "additionalProperties": False},
            }
            for t in TOOLS.values()
        ]
