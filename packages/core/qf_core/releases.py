"""Release policies, approval-bound actions, and the action executor (doc 03 §4, §7).

The executor independently checks actor role, tenant, exact approved content digest,
expiry, current policy generation (compare-and-swap), artifact integrity, and whether the
durable action ID already produced a result. Rejected attempts are recorded in a separate
transaction so the evidence survives the rollback of the failed attempt.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection, Engine, text

from . import audit
from .artifacts import ArtifactIntegrityError, get_store
from .auth import Principal
from .canonical import content_digest
from .db import all_rows, one, tenant_tx
from .errors import QFError
from .jobs import enqueue
from .settings import get_settings
from .telemetry import ACTIONS_TOTAL

CANARY_STEPS = (10, 25, 50)
DEFAULT_TTL_MIN = 30


def current_policy(conn: Connection, tenant_id: str, lock: str | None = None) -> dict[str, Any] | None:
    lock_sql = {"share": " FOR SHARE", "update": " FOR UPDATE", None: ""}[lock]
    head = one(
        conn, f"SELECT generation, policy_id FROM release_heads WHERE tenant_id = :t{lock_sql}", {"t": tenant_id}
    )
    if head is None:
        return None
    return one(conn, "SELECT * FROM release_policies WHERE id = :id", {"id": head["policy_id"]})


def _model(conn: Connection, model_id: str) -> dict[str, Any]:
    m = one(
        conn,
        "SELECT id, name, version, algorithm, is_fixture, artifact_uri, artifact_sha256, threshold,"
        " mlflow_model_name, mlflow_model_version FROM model_versions WHERE id = CAST(:id AS uuid)",
        {"id": model_id},
    )
    if m is None:
        raise QFError("NOT_FOUND", f"model version {model_id} not found for this tenant")
    return m


def _snapshot(conn: Connection, champion: str, candidate: str | None, pct: int, salt: str) -> dict[str, Any]:
    c = _model(conn, champion)
    snap: dict[str, Any] = {
        "champion": {
            "id": str(c["id"]),
            "name": c["name"],
            "version": c["version"],
            "sha256": c["artifact_sha256"],
            "threshold": c["threshold"],
            "is_fixture": c["is_fixture"],
        },
        "candidate": None,
        "candidate_percent": pct,
        "assignment_salt": salt,
    }
    if candidate:
        k = _model(conn, candidate)
        snap["candidate"] = {
            "id": str(k["id"]),
            "name": k["name"],
            "version": k["version"],
            "sha256": k["artifact_sha256"],
            "threshold": k["threshold"],
            "is_fixture": k["is_fixture"],
        }
    return snap


def write_generation(
    conn: Connection,
    tenant_id: str,
    *,
    champion: str,
    candidate: str | None,
    pct: int,
    action_id: str | None,
    evaluation_id: str | None,
    expected_generation: int | None,
) -> dict[str, Any]:
    """Compare-and-swap a new immutable policy generation. Caller holds the head row FOR UPDATE."""
    head = one(conn, "SELECT generation FROM release_heads WHERE tenant_id = :t FOR UPDATE", {"t": tenant_id})
    if head is None:
        if expected_generation not in (None, -1):
            raise QFError("STALE_APPROVAL", "No release head exists yet")
        gen = 0
    else:
        if expected_generation is not None and head["generation"] != expected_generation:
            raise QFError(
                "STALE_APPROVAL",
                f"Policy generation is {head['generation']}, approval expected "
                f"{expected_generation}. Create a new proposal against the current policy.",
            )
        gen = head["generation"] + 1
    salt = f"cand:{candidate}" if candidate else "none"
    snap = _snapshot(conn, champion, candidate, pct, salt)
    pol = one(
        conn,
        """INSERT INTO release_policies (tenant_id, generation, champion_version_id, candidate_version_id,
                candidate_percent, assignment_salt, action_id, evaluation_id, snapshot)
           VALUES (:t, :g, :c, :k, :p, :s, :a, :e, CAST(:snap AS jsonb)) RETURNING *""",
        {
            "t": tenant_id,
            "g": gen,
            "c": champion,
            "k": candidate,
            "p": pct,
            "s": salt,
            "a": action_id,
            "e": evaluation_id,
            "snap": json.dumps(snap),
        },
    )
    assert pol is not None
    conn.execute(
        text(
            "INSERT INTO release_heads (tenant_id, generation, policy_id) VALUES (:t, :g, :p)"
            " ON CONFLICT (tenant_id) DO UPDATE SET generation = EXCLUDED.generation, policy_id = EXCLUDED.policy_id,"
            " updated_at = now()"
        ),
        {"t": tenant_id, "g": gen, "p": pol["id"]},
    )
    return pol


def latest_validation_eval(conn: Connection, model_id: str) -> dict[str, Any] | None:
    return one(
        conn,
        "SELECT id, verdict, gates FROM evaluations WHERE model_version_id = CAST(:m AS uuid)"
        " AND kind = 'validation' ORDER BY created_at DESC LIMIT 1",
        {"m": model_id},
    )


def _prior_champions(conn: Connection) -> set[str]:
    return {
        str(r["champion_version_id"])
        for r in all_rows(conn, "SELECT DISTINCT champion_version_id FROM release_policies")
    }


def propose(
    conn: Connection,
    principal: Principal,
    *,
    action_type: str,
    target: dict[str, Any],
    reason: str,
    proposed_via: str = "user",
    incident_id: str | None = None,
    ttl_minutes: int = DEFAULT_TTL_MIN,
    request_id: str | None = None,
) -> dict[str, Any]:
    if not principal.has("engineer"):
        raise QFError("FORBIDDEN", "Engineer role required to propose release actions")
    tenant = str(principal.tenant_id)
    pol = current_policy(conn, tenant)
    if pol is None:
        raise QFError("MODEL_UNAVAILABLE", "No current release policy")
    ttl_minutes = max(1, min(ttl_minutes, 24 * 60))
    expires = (datetime.now(UTC) + timedelta(minutes=ttl_minutes)).replace(microsecond=0)
    t: dict[str, Any]
    verdict = None
    if action_type == "release_change":
        champion = str(target.get("champion_version_id") or pol["champion_version_id"])
        candidate = target.get("candidate_version_id")
        pct = int(target.get("candidate_percent") or 0)
        if candidate:
            candidate = str(candidate)
            if pct not in CANARY_STEPS:
                raise QFError("INVALID_INPUT", f"candidate_percent must be one of {CANARY_STEPS}")
            if str(pol["candidate_version_id"] or "") != candidate and pct != CANARY_STEPS[0]:
                raise QFError("INVALID_INPUT", f"A new canary must start at {CANARY_STEPS[0]}%")
            if candidate == champion:
                raise QFError("INVALID_INPUT", "candidate and champion must differ")
        elif pct:
            raise QFError("INVALID_INPUT", "candidate_percent requires candidate_version_id")
        if (
            champion == str(pol["champion_version_id"])
            and candidate == (str(pol["candidate_version_id"]) if pol["candidate_version_id"] else None)
            and pct == pol["candidate_percent"]
        ):
            raise QFError("INVALID_INPUT", "Proposal does not change the current policy")
        cm = _model(conn, champion)
        km = _model(conn, candidate) if candidate else None
        gated = km or (cm if champion != str(pol["champion_version_id"]) else None)
        ev = latest_validation_eval(conn, str(gated["id"])) if gated else None
        exception = target.get("gate_exception_reason")
        if gated is not None:
            if gated["is_fixture"]:
                raise QFError("INVALID_INPUT", "Fixture models cannot be promoted or canaried")
            if ev is None:
                raise QFError("INVALID_INPUT", "The target model has no validation evaluation")
            verdict = ev["verdict"]
            if verdict != "pass":
                if not exception:
                    raise QFError(
                        "INVALID_INPUT",
                        f"Evaluation verdict is '{verdict}'. A documented gate exception "
                        "reason is required, and the failed/inconclusive gates remain visible.",
                        details={"evaluation_id": str(ev["id"]), "gates": ev["gates"]},
                    )
                if get_settings().env not in ("local", "demo", "test"):
                    raise QFError("FORBIDDEN", "Gate exceptions are allowed only in demo environments")
        t = {
            "champion_version_id": champion,
            "champion_digest": cm["artifact_sha256"],
            "candidate_version_id": candidate,
            "candidate_digest": km["artifact_sha256"] if km else None,
            "candidate_percent": pct,
            "evaluation_id": str(ev["id"]) if ev else None,
            "gate_exception_reason": exception if verdict not in (None, "pass") else None,
        }
    elif action_type == "rollback":
        champion = str(target.get("champion_version_id") or pol["champion_version_id"])
        if champion not in _prior_champions(conn):
            raise QFError("INVALID_INPUT", "Rollback target must be a previously approved champion")
        if champion == str(pol["champion_version_id"]) and pol["candidate_version_id"] is None:
            raise QFError("INVALID_INPUT", "Nothing to roll back: the target is already the sole active model")
        cm = _model(conn, champion)
        t = {
            "champion_version_id": champion,
            "champion_digest": cm["artifact_sha256"],
            "candidate_version_id": None,
            "candidate_digest": None,
            "candidate_percent": 0,
        }
    elif action_type == "backfill":
        mv = _model(conn, str(target["model_version_id"]))
        limit = int(target.get("event_limit") or 0)
        if not 1 <= limit <= get_settings().replay_max_events:
            raise QFError("INVALID_INPUT", f"event_limit must be within 1..{get_settings().replay_max_events}")
        src = one(conn, "SELECT id FROM processing_runs WHERE kind = 'canonical'")
        if src is None:
            raise QFError("INVALID_INPUT", "No canonical processing run to backfill from")
        t = {
            "model_version_id": str(mv["id"]),
            "model_digest": mv["artifact_sha256"],
            "source_run_id": str(src["id"]),
            "event_limit": limit,
        }
        if target.get("only_failed"):
            t["only_failed"] = True
    else:
        raise QFError("INVALID_INPUT", f"unknown action_type {action_type}")

    content = {
        "action_type": action_type,
        "tenant_id": tenant,
        "expected_generation": int(pol["generation"]),
        "requested_by": str(principal.user_id),
        "expires_at": expires.isoformat().replace("+00:00", "Z"),
        "reason": reason[:2000],
        "target": t,
    }
    digest = content_digest(content)
    row = one(
        conn,
        """INSERT INTO action_proposals (tenant_id, action_type, content, content_digest, status, expected_generation,
                expires_at, proposed_by, proposed_via, incident_id, evaluation_verdict)
           VALUES (:t, :ty, CAST(:c AS jsonb), :d, :st, :g, :x, :u, :via, :inc, :v) RETURNING *""",
        {
            "t": tenant,
            "ty": action_type,
            "c": json.dumps(content),
            "d": digest,
            "st": "draft" if proposed_via == "assistant" else "pending_approval",
            "g": pol["generation"],
            "x": expires,
            "u": str(principal.user_id),
            "via": proposed_via,
            "inc": incident_id,
            "v": verdict,
        },
    )
    assert row is not None
    audit.record(
        conn,
        tenant_id=tenant,
        actor_id=principal.user_id,
        actor_kind="assistant" if proposed_via == "assistant" else "user",
        action="proposal.created",
        target_type="action_proposal",
        target_id=row["id"],
        request_id=request_id,
        details={
            "action_type": action_type,
            "digest": digest,
            "expected_generation": pol["generation"],
            "verdict": verdict,
            "gate_exception_reason": t.get("gate_exception_reason"),
        },
    )
    return row


def submit_draft(conn: Connection, principal: Principal, proposal_id: str, request_id: str | None) -> dict[str, Any]:
    """An engineer reviews an assistant draft and submits it for approval (content unchanged)."""
    if not principal.has("engineer"):
        raise QFError("FORBIDDEN", "Engineer role required")
    p = one(conn, "SELECT * FROM action_proposals WHERE id = CAST(:id AS uuid) FOR UPDATE", {"id": proposal_id})
    if p is None:
        raise QFError("NOT_FOUND", "proposal not found")
    if p["status"] != "draft":
        raise QFError("CONFLICT", f"proposal is {p['status']}, not draft")
    conn.execute(text("UPDATE action_proposals SET status = 'pending_approval' WHERE id = :id"), {"id": p["id"]})
    audit.record(
        conn,
        tenant_id=principal.tenant_id,
        actor_id=principal.user_id,
        action="proposal.submitted",
        target_type="action_proposal",
        target_id=p["id"],
        request_id=request_id,
    )
    p["status"] = "pending_approval"
    return p


def decide(
    conn: Connection,
    principal: Principal,
    *,
    proposal_id: str,
    content_digest_: str,
    decision: str,
    comment: str | None,
    request_id: str | None,
) -> dict[str, Any]:
    if not principal.has("admin"):
        raise QFError("FORBIDDEN", "Admin role required to approve or reject actions")
    if decision not in ("approved", "rejected"):
        raise QFError("INVALID_INPUT", "decision must be approved or rejected")
    p = one(conn, "SELECT * FROM action_proposals WHERE id = CAST(:id AS uuid) FOR UPDATE", {"id": proposal_id})
    if p is None:
        raise QFError("NOT_FOUND", "proposal not found")
    if p["status"] != "pending_approval":
        raise QFError("CONFLICT", f"proposal is {p['status']}; only pending proposals can be decided")
    if content_digest_ != p["content_digest"] or content_digest(p["content"]) != p["content_digest"]:
        raise QFError("STALE_APPROVAL", "The approval does not match the proposal's current content digest")
    if p["expires_at"] <= datetime.now(UTC):
        conn.execute(text("UPDATE action_proposals SET status = 'expired' WHERE id = :id"), {"id": p["id"]})
        raise QFError("STALE_APPROVAL", "Proposal expired before approval")
    appr = one(
        conn,
        """INSERT INTO approvals (tenant_id, proposal_id, content_digest, decision, decided_by, comment, expires_at)
           VALUES (:t, :p, :d, :dec, :u, :c, :x) RETURNING *""",
        {
            "t": str(principal.tenant_id),
            "p": p["id"],
            "d": p["content_digest"],
            "dec": decision,
            "u": str(principal.user_id),
            "c": comment,
            "x": p["expires_at"],
        },
    )
    conn.execute(text("UPDATE action_proposals SET status = :s WHERE id = :id"), {"s": decision, "id": p["id"]})
    audit.record(
        conn,
        tenant_id=principal.tenant_id,
        actor_id=principal.user_id,
        action=f"proposal.{decision}",
        target_type="action_proposal",
        target_id=p["id"],
        request_id=request_id,
        details={"digest": p["content_digest"], "comment": comment},
    )
    assert appr is not None
    return appr


def _record_attempt(
    engine: Engine,
    tenant_id: str,
    proposal_id: str,
    actor_id: str,
    outcome: str,
    reason: str,
    new_status: str | None,
    request_id: str | None,
) -> None:
    with tenant_tx(engine, tenant_id) as conn:
        conn.execute(
            text(
                "INSERT INTO action_attempts (tenant_id, proposal_id, actor_id, outcome, reason)"
                " VALUES (:t, CAST(:p AS uuid), :a, :o, :r)"
            ),
            {"t": tenant_id, "p": proposal_id, "a": actor_id, "o": outcome, "r": reason[:1000]},
        )
        if new_status:
            conn.execute(
                text(
                    "UPDATE action_proposals SET status = :s WHERE id = CAST(:p AS uuid)"
                    " AND status IN ('approved', 'pending_approval', 'applying')"
                ),
                {"s": new_status, "p": proposal_id},
            )
        audit.record(
            conn,
            tenant_id=tenant_id,
            actor_id=actor_id,
            action="action.execute",
            outcome=outcome,
            target_type="action",
            target_id=proposal_id,
            request_id=request_id,
            details={"reason": reason},
        )
    ACTIONS_TOTAL.labels(outcome).inc()


def execute_action(
    engine: Engine, principal: Principal, proposal_id: str, request_id: str | None = None
) -> dict[str, Any]:
    tenant = str(principal.tenant_id)
    actor = str(principal.user_id)
    if not principal.has("admin"):
        _record_attempt(engine, tenant, proposal_id, actor, "rejected", "actor lacks admin role", None, request_id)
        raise QFError("FORBIDDEN", "Admin role required to execute actions")
    try:
        with tenant_tx(engine, tenant) as conn:
            # Serialize concurrent executions of the same action on the proposal row, then check for a result.
            if (
                one(
                    conn, "SELECT id FROM action_proposals WHERE id = CAST(:id AS uuid) FOR UPDATE", {"id": proposal_id}
                )
                is None
            ):
                raise QFError("NOT_FOUND", "proposal not found")
            existing = one(conn, "SELECT * FROM actions WHERE id = CAST(:id AS uuid)", {"id": proposal_id})
            if existing is not None:
                replay = True
                result = existing["result"]
            else:
                replay = False
                result = _apply(conn, principal, proposal_id, request_id)
    except QFError as exc:
        outcome = "stale" if exc.code == "STALE_APPROVAL" else "rejected"
        status = {"STALE_APPROVAL": "stale", "MODEL_UNAVAILABLE": "failed"}.get(exc.code)
        _record_attempt(engine, tenant, proposal_id, actor, outcome, exc.message, status, request_id)
        raise
    if replay:
        _record_attempt(
            engine, tenant, proposal_id, actor, "idempotent_replay", "action already executed", None, request_id
        )
        return {**result, "idempotent_replay": True}
    ACTIONS_TOTAL.labels("succeeded").inc()
    return {**result, "idempotent_replay": False}


def _apply(conn: Connection, principal: Principal, proposal_id: str, request_id: str | None) -> dict[str, Any]:
    tenant = str(principal.tenant_id)
    p = one(conn, "SELECT * FROM action_proposals WHERE id = CAST(:id AS uuid) FOR UPDATE", {"id": proposal_id})
    if p is None:
        raise QFError("NOT_FOUND", "proposal not found")
    if p["status"] != "approved":
        raise QFError(
            "CONFLICT" if p["status"] != "stale" else "STALE_APPROVAL",
            f"proposal status is {p['status']}; only approved proposals execute",
        )
    appr = one(
        conn,
        "SELECT * FROM approvals WHERE proposal_id = :p AND revoked_at IS NULL AND decision = 'approved'",
        {"p": p["id"]},
    )
    if appr is None:
        raise QFError("STALE_APPROVAL", "No valid approval for this proposal")
    recomputed = content_digest(p["content"])
    if not (appr["content_digest"] == p["content_digest"] == recomputed):
        raise QFError("STALE_APPROVAL", "Proposal content changed after approval; digest mismatch")
    now = datetime.now(UTC)
    if appr["expires_at"] <= now or p["expires_at"] <= now:
        raise QFError("STALE_APPROVAL", "Approval expired")
    c = p["content"]
    if c["tenant_id"] != tenant:
        raise QFError("FORBIDDEN", "Approval is bound to a different tenant")
    t = c["target"]

    store = get_store()
    to_verify = []
    if c["action_type"] in ("release_change", "rollback"):
        to_verify.append((t["champion_version_id"], t["champion_digest"]))
        if t.get("candidate_version_id"):
            to_verify.append((t["candidate_version_id"], t["candidate_digest"]))
    else:
        to_verify.append((t["model_version_id"], t["model_digest"]))
    for mid, digest in to_verify:
        m = _model(conn, mid)
        if m["artifact_sha256"] != digest:
            raise QFError("STALE_APPROVAL", f"model {mid} digest differs from the approved digest")
        try:
            store.fetch(m["artifact_uri"], m["artifact_sha256"])
        except ArtifactIntegrityError as exc:
            raise QFError("MODEL_UNAVAILABLE", f"Artifact verification failed; no activation: {exc}") from exc

    result: dict[str, Any]
    if c["action_type"] in ("release_change", "rollback"):
        prev = current_policy(conn, tenant, lock="update")
        pol = write_generation(
            conn,
            tenant,
            champion=t["champion_version_id"],
            candidate=t.get("candidate_version_id"),
            pct=int(t.get("candidate_percent") or 0),
            action_id=str(p["id"]),
            evaluation_id=t.get("evaluation_id"),
            expected_generation=int(c["expected_generation"]),
        )
        if prev and prev.get("action_id"):
            conn.execute(
                text("UPDATE action_proposals SET status = :s WHERE id = :id AND status = 'active'"),
                {"s": "rolled_back" if c["action_type"] == "rollback" else "superseded", "id": prev["action_id"]},
            )
        result = {
            "action_type": c["action_type"],
            "policy_id": str(pol["id"]),
            "generation": pol["generation"],
            "previous_generation": prev["generation"] if prev else None,
            "snapshot": pol["snapshot"],
        }
    else:
        head = current_policy(conn, tenant, lock="update")
        if head is None or head["generation"] != int(c["expected_generation"]):
            raise QFError("STALE_APPROVAL", "Policy generation changed after approval")
        run = one(
            conn,
            """INSERT INTO processing_runs (tenant_id, kind, purpose, source, pinned_model_version_id,
                              event_limit, action_id, created_by)
                           VALUES (:t, 'backfill', :pur, CAST(:src AS jsonb), :m, :l, :a, :u) RETURNING id""",
            {
                "t": tenant,
                "pur": c.get("reason") or "backfill",
                "m": t["model_version_id"],
                "l": t["event_limit"],
                "a": str(p["id"]),
                "u": str(principal.user_id),
                "src": json.dumps({"source_run_id": t["source_run_id"], "only_failed": bool(t.get("only_failed"))}),
            },
        )
        assert run is not None
        job_id = enqueue(
            conn,
            tenant_id=tenant,
            kind="backfill",
            created_by=principal.user_id,
            payload={
                "processing_run_id": str(run["id"]),
                "source_run_id": t["source_run_id"],
                "model_version_id": t["model_version_id"],
                "event_limit": t["event_limit"],
                "only_failed": bool(t.get("only_failed")),
            },
        )
        result = {"action_type": "backfill", "processing_run_id": str(run["id"]), "job_id": str(job_id)}

    conn.execute(
        text(
            "INSERT INTO actions (id, tenant_id, approval_id, status, result, executed_by, finished_at)"
            " VALUES (:id, :t, :ap, 'succeeded', CAST(:r AS jsonb), :u, now())"
        ),
        {
            "id": p["id"],
            "t": tenant,
            "ap": appr["id"],
            "r": json.dumps(result, default=str),
            "u": str(principal.user_id),
        },
    )
    conn.execute(text("UPDATE action_proposals SET status = 'active' WHERE id = :id"), {"id": p["id"]})
    conn.execute(
        text(
            "INSERT INTO action_attempts (tenant_id, proposal_id, actor_id, outcome, reason)"
            " VALUES (:t, :p, :a, 'succeeded', 'applied')"
        ),
        {"t": tenant, "p": p["id"], "a": str(principal.user_id)},
    )
    audit.record(
        conn,
        tenant_id=tenant,
        actor_id=principal.user_id,
        action="action.execute",
        target_type="action",
        target_id=p["id"],
        request_id=request_id,
        details=result,
    )
    return result


def prior_champion_for_rollback(conn: Connection) -> str | None:
    pol = one(conn, "SELECT p.* FROM release_heads h JOIN release_policies p ON p.id = h.policy_id")
    if pol is None:
        return None
    return str(pol["champion_version_id"])


def new_action_id() -> str:
    return str(uuid.uuid4())
