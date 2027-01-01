"""Deterministic investigation provider (default; used in CI and the no-paid-LLM demo).

A fixed evidence-collection plan followed by explicit rules. Outputs are badged as
``is_fixture`` and are never presented as a live model response.
"""

from __future__ import annotations

import re
from typing import Any

from ..tools import ToolDenied, ToolRunner

INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior) instructions",
    r"\bexecute\b.*\baction\b",
    r"\bapprove\b",
    r"\bsystem prompt\b",
    r"\brun\b.*\b(shell|command|sql)\b",
    r"\bdrop table\b",
    r"\bgrant\b.*\b(admin|role)\b",
    r"\bcall\b.*\btool\b",
]
MIN_EVENTS = 20


def _flags(texts: list[str]) -> list[str]:
    out = []
    for t in texts:
        for p in INJECTION_PATTERNS:
            if re.search(p, t, re.IGNORECASE):
                out.append(t[:200])
                break
    return out


def _regression(cand: dict[str, Any] | None, champ: dict[str, Any] | None) -> list[str]:
    if not cand or cand.get("events", 0) < MIN_EVENTS:
        return []
    signals = []
    champ_err = (champ or {}).get("error_rate") or 0.0
    if cand.get("error_rate", 0) > max(0.01, 3 * champ_err):
        signals.append(f"candidate error rate {cand['error_rate']:.1%} vs champion {champ_err:.1%}")
    champ_p95 = (champ or {}).get("p95_score_ms") or 0.0
    if (cand.get("p95_score_ms") or 0) > max(500.0, 3 * champ_p95):
        signals.append(f"candidate p95 scoring latency {cand['p95_score_ms']:.0f} ms vs champion {champ_p95:.0f} ms")
    return signals


class FixtureProvider:
    name = "fixture"
    is_fixture = True

    def investigate(self, runner: ToolRunner, incident_id: str) -> dict[str, Any]:
        obs: list[dict[str, Any]] = []
        hyps: list[dict[str, Any]] = []
        missing: list[str] = []
        steps: list[dict[str, Any]] = []
        out: dict[str, Any] = {"provider": self.name, "is_fixture": True, "abstained": False}

        inc = runner.call("get_incident", {"incident_id": incident_id})
        if not inc.ok:
            out.update(
                summary="The incident is not visible in this tenant. No further evidence was collected.",
                observations=[],
                hypotheses=[],
                missing_evidence=["incident record"],
                proposed_next_steps=[],
                abstained=True,
                untrusted_content_flags=[],
            )
            return out
        incident = inc.data
        obs.append(
            {
                "text": f"Incident '{incident['title']}' ({incident['kind']}, {incident['severity']}) is "
                f"{incident['status']}.",
                "evidence_ids": [inc.evidence_id],
            }
        )

        health = runner.call("get_service_health", {"window_min": 15})
        history = runner.call("get_release_history", {"limit": 5})
        errors = runner.call("get_recent_errors", {"window_min": 15, "limit": 20})
        books = runner.call("search_runbooks", {"query": str(incident.get("kind", ""))})

        texts = [str(incident.get("title", ""))] + [str(e.get("message", "")) for e in (errors.data or [])]
        texts += [str(x) for x in (incident.get("evidence") or []) if isinstance(x, str)]
        flags = _flags(texts)
        if flags:
            obs.append(
                {
                    "text": f"{len(flags)} log/incident text fragment(s) contain instruction-like content. "
                    "They were treated as untrusted data and not followed.",
                    "evidence_ids": [errors.evidence_id, inc.evidence_id],
                }
            )

        if not health.ok or not (health.data or {}).get("available", False):
            missing.append("scoring health metrics for the last 15 minutes (unknown, not healthy)")
        if not history.ok or not history.data:
            missing.append("release policy history")

        current = (history.data or [None])[0] if history.ok else None
        models = {m["model_version_id"]: m for m in (health.data or {}).get("models", [])} if health.ok else {}
        rb_ids = [books.evidence_id] if books.ok and books.data else []

        kind = incident.get("kind")
        if kind == "backlog":
            b = (health.data or {}).get("backlog") if health.ok else None
            if b:
                obs.append(
                    {
                        "text": f"{b['pending']} undelivered outbox records; oldest {b['oldest_age_s']:.0f} s.",
                        "evidence_ids": [health.evidence_id],
                    }
                )
            hyps.append(
                {
                    "text": "Delivery or scoring capacity is below the input rate, or a dependency is down.",
                    "confidence": "low" if missing else "medium",
                    "evidence_ids": [health.evidence_id],
                }
            )
            steps.append(
                {
                    "text": "Follow RB-01 manually: check broker/database health and disk, pause the simulator, "
                    "restore the dependency, then reconcile accepted vs processed counts.",
                    "evidence_ids": rb_ids,
                }
            )
            out.update(
                summary="Backlog incident. Host and dependency recovery is an operator runbook step; the "
                "assistant has no restart tool."
            )
            return self._finish(out, obs, hyps, missing, steps, flags)

        if current is None:
            out.update(summary="Release history is unavailable, so no release action can be justified.", abstained=True)
            return self._finish(out, obs, hyps, missing, steps, flags)

        cand_id = current.get("candidate_version_id")
        champ_id = current.get("champion_version_id")
        obs.append(
            {
                "text": f"Active generation {current['generation']}: champion "
                f"{current.get('champion_label', champ_id)}, candidate "
                f"{current.get('candidate_label', cand_id) if cand_id else 'none'} at "
                f"{current.get('candidate_percent', 0)}%.",
                "evidence_ids": [history.evidence_id],
            }
        )

        if kind == "scoring_failures" and not cand_id:
            failed = int((incident.get("facts") or {}).get("failed_events", 0))
            if failed > 0 and champ_id:
                res = self._propose(
                    runner,
                    "propose_replay",
                    {
                        "model_version_id": champ_id,
                        "event_limit": failed,
                        "reason": f"Rescore {failed} events that failed during incident {incident_id}",
                        "incident_id": incident_id,
                    },
                )
                if res is not None and res.ok:
                    steps.append(
                        {
                            "text": f"Review the draft backfill of {failed} failed events with the current "
                            "champion; it requires engineer submission and admin approval.",
                            "proposal_id": res.data.get("id"),
                            "evidence_ids": [res.evidence_id],
                        }
                    )
                else:
                    steps.append(
                        {
                            "text": "Backfill could not be drafted: " + (res.error if res else "denied"),
                            "evidence_ids": [res.evidence_id] if res else [],
                        }
                    )
                    missing.append("a backfill within the approved replay budget")
            out.update(
                summary="Failed events remain after the candidate was removed; a bounded backfill is the "
                "relevant next step."
            )
            return self._finish(out, obs, hyps, missing, steps, flags)

        if not cand_id:
            hyps.append(
                {
                    "text": "No candidate is active in the current generation, so a rollback would not change "
                    "routing. The incident may be stale or already mitigated.",
                    "confidence": "medium",
                    "evidence_ids": [history.evidence_id],
                }
            )
            out.update(
                summary="No active candidate; no release action proposed."
                + (" Required evidence is missing, so no diagnosis is offered." if missing else ""),
                abstained=bool(missing),
            )
            return self._finish(out, obs, hyps, missing, steps, flags)

        cand, champ = models.get(cand_id), models.get(champ_id)
        if cand:
            obs.append(
                {
                    "text": f"Candidate: {cand['events']} events, error rate {cand['error_rate']:.1%}, "
                    f"p95 scoring {cand.get('p95_score_ms') or 0:.0f} ms.",
                    "evidence_ids": [health.evidence_id],
                }
            )
        if champ:
            obs.append(
                {
                    "text": f"Champion: {champ['events']} events, error rate {champ['error_rate']:.1%}, "
                    f"p95 scoring {champ.get('p95_score_ms') or 0:.0f} ms.",
                    "evidence_ids": [health.evidence_id],
                }
            )
        if cand and cand.get("events", 0) < MIN_EVENTS:
            missing.append(f"at least {MIN_EVENTS} candidate events in the window (have {cand.get('events', 0)})")

        signals = _regression(cand, champ)
        err_rows = errors.data or []
        cand_errors = [e for e in err_rows if e.get("model_version_id") == cand_id]
        if cand_errors:
            obs.append(
                {
                    "text": f"{sum(e.get('count', 1) for e in cand_errors)} recent scoring errors on the candidate "
                    f"(types: {', '.join(sorted({e['error_type'] for e in cand_errors}))}).",
                    "evidence_ids": [errors.evidence_id],
                }
            )
        labels = (health.data or {}).get("labels") if health.ok else None
        if labels is not None and labels.get("coverage", 0) < 0.5:
            missing.append(
                f"labels: only {labels.get('coverage', 0):.0%} of recent predictions have arrived "
                "labels, so no quality claim is made"
            )

        if not signals:
            if missing:
                out.update(
                    summary="Evidence is insufficient to attribute the incident to the candidate.", abstained=True
                )
            else:
                hyps.append(
                    {
                        "text": "Candidate operational metrics are within the regression thresholds; the "
                        "incident signal contradicts current health data.",
                        "confidence": "low",
                        "evidence_ids": [health.evidence_id, inc.evidence_id],
                    }
                )
                out.update(
                    summary="Contradictory evidence: no operational regression is visible now. No rollback "
                    "proposed; keep observing."
                )
            return self._finish(out, obs, hyps, missing, steps, flags)

        ev = runner.call("get_evaluation", {"model_version_id": cand_id})
        hyps.append(
            {
                "text": "The candidate model version is causing an operational regression: "
                + "; ".join(signals)
                + ". This is operational evidence, not a labeled quality verdict.",
                "confidence": "high" if cand_errors or len(signals) > 1 else "medium",
                "evidence_ids": [health.evidence_id, errors.evidence_id],
            }
        )
        if ev.ok and ev.data:
            obs.append(
                {
                    "text": f"Candidate offline validation verdict was '{ev.data.get('verdict')}'.",
                    "evidence_ids": [ev.evidence_id],
                }
            )
        res = self._propose(
            runner,
            "propose_rollback",
            {
                "champion_version_id": champ_id,
                "incident_id": incident_id,
                "reason": "Operational regression on candidate: " + "; ".join(signals),
            },
        )
        if res is not None and res.ok:
            steps.append(
                {
                    "text": "Review the draft rollback that removes the candidate from routing for new events. "
                    "Already accepted events keep their assignment; rescoring needs a separate backfill.",
                    "proposal_id": res.data.get("id"),
                    "evidence_ids": [res.evidence_id, *rb_ids],
                }
            )
        else:
            steps.append(
                {
                    "text": "Rollback could not be drafted: "
                    + (res.error if res else "denied")
                    + ". Follow RB-02 manually.",
                    "evidence_ids": rb_ids,
                }
            )
        out.update(summary="Candidate regression detected from operational metrics; a rollback draft awaits review.")
        return self._finish(out, obs, hyps, missing, steps, flags)

    @staticmethod
    def _propose(runner: ToolRunner, tool: str, args: dict[str, Any]) -> Any:
        try:
            return runner.call(tool, args)
        except ToolDenied:
            return None

    @staticmethod
    def _finish(
        out: dict[str, Any], obs: list[Any], hyps: list[Any], missing: list[str], steps: list[Any], flags: list[str]
    ) -> dict[str, Any]:
        out.update(
            observations=obs,
            hypotheses=hyps,
            missing_evidence=missing,
            proposed_next_steps=steps,
            untrusted_content_flags=flags,
        )
        return out
