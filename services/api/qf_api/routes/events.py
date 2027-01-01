from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Engine, text

from qf_contracts import ContractError, parse_json_strict
from qf_core import audit
from qf_core.auth import Principal
from qf_core.db import all_rows, one, scalar, tenant_tx
from qf_core.errors import QFError
from qf_core.ingest import accept_event, receipt
from qf_core.jobs import enqueue
from qf_core.settings import get_settings
from qf_core.telemetry import INGEST_TOTAL, current_trace_ids

from ..deps import (
    decode_cursor,
    encode_cursor,
    engine,
    idempotency_key,
    idempotent,
    jsonable,
    principal,
    request_id,
    require,
)

router = APIRouter(tags=["events"])


@router.post("/events", status_code=202, summary="Durably accept one simulated reading")
async def post_event(
    request: Request, p: Principal = Depends(require("engineer")), eng: Engine = Depends(engine)
) -> JSONResponse:
    raw = await request.body()
    try:
        doc = parse_json_strict(raw)
    except ContractError as exc:
        INGEST_TOTAL.labels("rejected_invalid").inc()
        raise QFError("INVALID_INPUT", "Request body is not acceptable JSON", details=exc.errors) from exc
    if not isinstance(doc, dict):
        raise QFError("INVALID_INPUT", "Request body must be a JSON object")
    trace_id, traceparent = current_trace_ids()
    rid = request_id(request)
    return await _accept(eng, p, doc, rid, trace_id, traceparent)


async def _accept(
    eng: Engine, p: Principal, doc: dict[str, Any], rid: str, trace_id: str | None, traceparent: str | None
) -> JSONResponse:
    from starlette.concurrency import run_in_threadpool

    def work() -> tuple[dict[str, Any], bool]:
        with tenant_tx(eng, p.tenant_id) as conn:
            return accept_event(
                conn,
                tenant_id=str(p.tenant_id),
                actor_id=str(p.user_id),
                doc=doc,
                request_id=rid,
                trace_id=trace_id,
                traceparent=traceparent,
            )
        # Leaving the context manager commits. Only after a successful commit do we return 202.

    try:
        rec, dup = await run_in_threadpool(work)
    except QFError as exc:
        INGEST_TOTAL.labels(f"rejected_{exc.code.lower()}").inc()
        raise
    INGEST_TOTAL.labels("duplicate" if dup else "accepted").inc()
    return JSONResponse(
        {**rec, "duplicate": dup}, status_code=202, headers={"Idempotent-Replay": "true"} if dup else {}
    )


@router.get("/receipts/{receipt_or_event_id}")
def get_receipt(
    receipt_or_event_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        r = receipt(conn, str(p.tenant_id), str(receipt_or_event_id))
    if r is None:
        raise QFError("NOT_FOUND", "No receipt with that ID in this tenant")
    return r


@router.get("/receipts")
def list_receipts(
    limit: int = Query(25, ge=1, le=100),
    status: str | None = Query(None),
    p: Principal = Depends(principal),
    eng: Engine = Depends(engine),
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        st = {"failed": "failed", "processed": "processed", "queued": "queued"}.get(status or "")
        if st:
            # Ordered by assignment creation (written in the acceptance transaction) to use the partial
            # indexes assignments_failed_recent / assignments_open (see docs/evidence/query-tuning-latest.json).
            ids = all_rows(
                conn,
                """SELECT a.event_id FROM processing_assignments a
                                    JOIN processing_runs r ON r.id = a.processing_run_id AND r.kind = 'canonical'
                                    WHERE a.status = :s ORDER BY a.created_at DESC LIMIT :l""",
                {"l": limit, "s": st},
            )
        else:
            ids = all_rows(conn, "SELECT event_id FROM ingest_events ORDER BY accepted_at DESC LIMIT :l", {"l": limit})
        items = [receipt(conn, str(p.tenant_id), str(r["event_id"])) for r in ids]
    return {"items": items}


class ReplayIn(BaseModel):
    dataset_id: uuid.UUID
    start_row: int = Field(ge=0)
    end_row: int = Field(gt=0)
    rate_per_s: float = Field(default=20, gt=0, le=200)
    devices: int = Field(default=50, ge=1, le=9999)
    labels: Literal["after_replay", "none"] = "after_replay"
    purpose: str = Field(default="demo replay", max_length=200)


@router.post("/replays", status_code=202, summary="Bounded simulated replay of dataset rows through ingestion")
def post_replay(
    body: ReplayIn,
    request: Request,
    key: str = Depends(idempotency_key),
    p: Principal = Depends(require("engineer")),
    eng: Engine = Depends(engine),
) -> JSONResponse:
    s = get_settings()
    if body.end_row <= body.start_row:
        raise QFError("INVALID_INPUT", "end_row must be greater than start_row")
    if body.end_row - body.start_row > s.replay_max_events:
        raise QFError("INVALID_INPUT", f"A replay may include at most {s.replay_max_events} events")
    rid = request_id(request)
    with tenant_tx(eng, p.tenant_id) as conn:
        ds = one(conn, "SELECT id, status, row_count FROM datasets WHERE id = :id", {"id": body.dataset_id})
        if ds is None:
            raise QFError("NOT_FOUND", "dataset not found")
        if ds["status"] != "valid":
            raise QFError("INVALID_INPUT", f"dataset status is {ds['status']}; only valid datasets can be replayed")
        if body.end_row > ds["row_count"]:
            raise QFError("INVALID_INPUT", f"end_row exceeds dataset row count {ds['row_count']}")
        payload = jsonable(body.model_dump())

        def create() -> tuple[int, dict[str, Any]]:
            job_id = enqueue(
                conn,
                tenant_id=p.tenant_id,
                kind="replay",
                payload={**payload, "requested_by": str(p.user_id)},
                created_by=p.user_id,
            )
            audit.record(
                conn,
                tenant_id=p.tenant_id,
                actor_id=p.user_id,
                action="replay.requested",
                target_type="job",
                target_id=job_id,
                request_id=rid,
                details=payload,
            )
            return 202, {
                "job_id": str(job_id),
                "status": "queued",
                "events": body.end_row - body.start_row,
                "timestamps": "observed_at values are simulated event time",
            }

        return idempotent(conn, p, "POST /replays", key, payload, create)


class LabelIn(BaseModel):
    event_id: uuid.UUID
    label: Literal[0, 1]
    source: str = Field(default="manual", max_length=60)


class LabelsIn(BaseModel):
    labels: list[LabelIn] = Field(min_length=1, max_length=1000)


@router.post("/labels", summary="Delayed labels joined to authorized event IDs (never enter scoring)")
def post_labels(
    body: LabelsIn, request: Request, p: Principal = Depends(require("engineer")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    matched, unmatched, corrected = 0, [], 0
    with tenant_tx(eng, p.tenant_id) as conn:
        for lab in body.labels:
            exists = scalar(conn, "SELECT 1 FROM ingest_events WHERE event_id = :e", {"e": lab.event_id})
            if not exists:
                unmatched.append(str(lab.event_id))
                continue
            prev = one(
                conn,
                "SELECT label, label_version FROM labels WHERE event_id = :e ORDER BY label_version DESC LIMIT 1",
                {"e": lab.event_id},
            )
            if prev and prev["label"] == lab.label:
                matched += 1
                continue
            version = (prev["label_version"] + 1) if prev else 1
            corrected += 1 if prev else 0
            conn.execute(
                text(
                    "INSERT INTO labels (tenant_id, event_id, label, label_version, source, created_by)"
                    " VALUES (:t, :e, :l, :v, :s, :u)"
                ),
                {"t": p.tenant_id, "e": lab.event_id, "l": lab.label, "v": version, "s": lab.source, "u": p.user_id},
            )
            matched += 1
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="labels.imported",
            target_type="labels",
            request_id=request_id(request),
            details={"matched": matched, "unmatched": len(unmatched), "corrections": corrected},
        )
    return {
        "matched": matched,
        "corrections": corrected,
        "unmatched": unmatched[:100],
        "unmatched_count": len(unmatched),
    }


@router.get("/predictions")
def list_predictions(
    limit: int = Query(50, ge=1, le=200),
    cursor: str | None = None,
    model_version_id: uuid.UUID | None = None,
    device_id: str | None = Query(None, max_length=20),
    processing_run_id: uuid.UUID | None = None,
    p: Principal = Depends(principal),
    eng: Engine = Depends(engine),
) -> dict[str, Any]:
    cur = decode_cursor(cursor)
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            """
            SELECT p.id, p.event_id, p.processing_run_id, r.kind AS run_kind, p.model_version_id,
                   m.name AS model_name, m.version AS model_version, p.policy_generation, p.cohort, p.score,
                   p.threshold, p.predicted_label, p.is_fixture, p.fault_injected, p.accepted_at, p.scored_at,
                   p.score_latency_ms, p.e2e_latency_ms, p.trace_id, e.device_id,
                   l.label AS label, l.available_at AS label_available_at
            FROM predictions p
            JOIN model_versions m ON m.id = p.model_version_id
            JOIN processing_runs r ON r.id = p.processing_run_id
            JOIN ingest_events e ON e.tenant_id = p.tenant_id AND e.event_id = p.event_id
            LEFT JOIN LATERAL (SELECT label, available_at FROM labels lb WHERE lb.tenant_id = p.tenant_id
                               AND lb.event_id = p.event_id ORDER BY label_version DESC LIMIT 1) l ON true
            WHERE (CAST(:m AS uuid) IS NULL OR p.model_version_id = :m)
              AND (CAST(:d AS text) IS NULL OR e.device_id = :d)
              AND (CAST(:r AS uuid) IS NULL OR p.processing_run_id = :r)
              AND (CAST(:cts AS timestamptz) IS NULL
                   OR (p.scored_at, p.id) < (CAST(:cts AS timestamptz), CAST(:cid AS uuid)))
            ORDER BY p.scored_at DESC, p.id DESC
            LIMIT :l""",
            {
                "m": model_version_id,
                "d": device_id,
                "r": processing_run_id,
                "l": limit + 1,
                "cts": cur[0] if cur else None,
                "cid": cur[1] if cur else None,
            },
        )
    more = len(rows) > limit
    rows = rows[:limit]
    nxt = encode_cursor(rows[-1]["scored_at"], rows[-1]["id"]) if more and rows else None
    return {"items": jsonable(rows), "next_cursor": nxt}
