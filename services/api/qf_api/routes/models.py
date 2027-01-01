from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import Engine

from qf_core import audit
from qf_core.auth import Principal
from qf_core.db import all_rows, one, tenant_tx
from qf_core.errors import QFError
from qf_core.jobs import enqueue
from qf_core.settings import get_settings

from ..deps import engine, idempotency_key, idempotent, jsonable, principal, request_id, require

router = APIRouter(tags=["models"])

MODEL_COLS = """m.id, m.name, m.version, m.algorithm, m.is_fixture, m.artifact_uri, m.artifact_sha256, m.threshold,
                m.params, m.provenance, m.dataset_id, m.split_manifest_id, m.training_job_id, m.mlflow_run_id,
                m.mlflow_model_name, m.mlflow_model_version, m.created_at"""


class TrainingIn(BaseModel):
    dataset_id: uuid.UUID
    algorithm: Literal["logreg", "hgb", "rf"]
    seed: int = Field(default=42, ge=0, le=2**31 - 1)
    max_candidates: int = Field(default=4, ge=1, le=4)
    model_name: str | None = Field(default=None, pattern=r"^[a-z0-9-]{3,40}$")


@router.post("/training-runs", status_code=202)
def post_training(
    body: TrainingIn,
    request: Request,
    key: str = Depends(idempotency_key),
    p: Principal = Depends(require("engineer")),
    eng: Engine = Depends(engine),
) -> JSONResponse:
    rid = request_id(request)
    with tenant_tx(eng, p.tenant_id) as conn:
        ds = one(conn, "SELECT status FROM datasets WHERE id = :id", {"id": body.dataset_id})
        if ds is None:
            raise QFError("NOT_FOUND", "dataset not found")
        if ds["status"] != "valid":
            raise QFError("INVALID_INPUT", f"dataset is {ds['status']}; training requires a valid dataset")
        payload = jsonable(body.model_dump())
        payload["model_name"] = payload["model_name"] or payload["algorithm"]

        def create() -> tuple[int, dict[str, Any]]:
            job_id = enqueue(
                conn, tenant_id=p.tenant_id, kind="train", payload=payload, created_by=p.user_id, max_attempts=2
            )
            audit.record(
                conn,
                tenant_id=p.tenant_id,
                actor_id=p.user_id,
                action="training.requested",
                target_type="job",
                target_id=job_id,
                request_id=rid,
                details=payload,
            )
            return 202, {"training_run_id": str(job_id), "status": "queued"}

        return idempotent(conn, p, "POST /training-runs", key, payload, create)


@router.get("/training-runs")
def list_training(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            """SELECT j.id, j.status, j.payload, j.error, j.attempts, j.created_at, j.finished_at,
                                        m.id AS model_version_id, m.name, m.version
                                 FROM jobs j LEFT JOIN model_versions m ON m.training_job_id = j.id
                                 WHERE j.kind = 'train' ORDER BY j.created_at DESC LIMIT 50""",
        )
    return {"items": jsonable(rows)}


@router.get("/training-runs/{run_id}")
def get_training(run_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        job = one(
            conn,
            "SELECT id, kind, status, payload, result, error, progress, attempts, max_attempts,"
            " lease_generation, created_at, finished_at FROM jobs WHERE id = :id AND kind = 'train'",
            {"id": run_id},
        )
        if job is None:
            raise QFError("NOT_FOUND", "training run not found")
        mv = one(conn, f"SELECT {MODEL_COLS} FROM model_versions m WHERE m.training_job_id = :id", {"id": run_id})
    s = get_settings()
    mlflow_link = None
    if mv and mv.get("mlflow_run_id") and s.mlflow_tracking_uri:
        mlflow_link = f"{s.mlflow_tracking_uri.rstrip('/')}/#/runs/{mv['mlflow_run_id']}"
    return jsonable(
        {
            **job,
            "model_version": mv,
            "mlflow_link": mlflow_link,
            "mlflow_note": "MLflow UI is operator-only; application authorization does not extend to it.",
        }
    )


@router.get("/models")
def list_models(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(
            conn,
            f"""
            SELECT {MODEL_COLS},
                   ev.id AS evaluation_id, ev.verdict, ev.report->'pr_auc' AS val_pr_auc,
                   ev.report->'recall' AS val_recall, ev.report->'counts' AS val_counts,
                   ft.id AS final_test_evaluation_id,
                   CASE WHEN pol.champion_version_id = m.id THEN 'champion'
                        WHEN pol.candidate_version_id = m.id THEN 'candidate' END AS release_role
            FROM model_versions m
            LEFT JOIN LATERAL (SELECT * FROM evaluations e WHERE e.model_version_id = m.id AND e.kind = 'validation'
                               ORDER BY created_at DESC LIMIT 1) ev ON true
            LEFT JOIN evaluations ft ON ft.model_version_id = m.id AND ft.kind = 'final_test'
            LEFT JOIN release_heads h ON h.tenant_id = m.tenant_id
            LEFT JOIN release_policies pol ON pol.id = h.policy_id
            ORDER BY m.created_at DESC""",
        )
    return {"items": jsonable(rows)}


@router.get("/models/{model_id}")
def get_model(model_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        mv = one(
            conn, f"SELECT {MODEL_COLS}, m.feature_schema FROM model_versions m WHERE m.id = :id", {"id": model_id}
        )
        if mv is None:
            raise QFError("NOT_FOUND", "model version not found")
        evs = all_rows(
            conn,
            "SELECT id, kind, verdict, created_at FROM evaluations WHERE model_version_id = :id"
            " ORDER BY created_at DESC",
            {"id": model_id},
        )
        split = (
            one(
                conn,
                "SELECT id, protocol, counts, boundaries, manifest_sha256 FROM split_manifests WHERE id = :s",
                {"s": mv["split_manifest_id"]},
            )
            if mv["split_manifest_id"]
            else None
        )
    return jsonable({**mv, "evaluations": evs, "split_manifest": split})


@router.get("/evaluations/{evaluation_id}")
def get_evaluation(
    evaluation_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        ev = one(
            conn,
            """SELECT e.*, m.name, m.version, m.algorithm, m.is_fixture, m.artifact_sha256, m.provenance
                          FROM evaluations e JOIN model_versions m ON m.id = e.model_version_id WHERE e.id = :id""",
            {"id": evaluation_id},
        )
    if ev is None:
        raise QFError("NOT_FOUND", "evaluation not found")
    return jsonable(ev)


@router.get("/comparisons")
def compare(
    baseline: uuid.UUID, candidate: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    """Validation-split comparison only. Locked test results are reported separately, once per version."""
    with tenant_tx(eng, p.tenant_id) as conn:
        out: dict[str, dict[str, Any]] = {}
        for role, mid in (("baseline", baseline), ("candidate", candidate)):
            mv = one(conn, f"SELECT {MODEL_COLS} FROM model_versions m WHERE m.id = :id", {"id": mid})
            if mv is None:
                raise QFError("NOT_FOUND", f"{role} model not found")
            ev = one(
                conn,
                "SELECT id, verdict, gates, report, baseline_model_version_id, created_at FROM evaluations"
                " WHERE model_version_id = :id AND kind = 'validation' ORDER BY created_at DESC LIMIT 1",
                {"id": mid},
            )
            out[role] = {"model": mv, "evaluation": ev}
    same_split = out["baseline"]["model"]["split_manifest_id"] == out["candidate"]["model"]["split_manifest_id"]
    return jsonable(
        {
            **out,
            "same_split_manifest": same_split,
            "note": None
            if same_split
            else "Models were evaluated on different split manifests; metrics are not directly comparable.",
        }
    )


@router.post(
    "/models/{model_id}/final-evaluation",
    status_code=202,
    summary="Evaluate the locked test split exactly once for this model version",
)
def final_eval(
    model_id: uuid.UUID, request: Request, p: Principal = Depends(require("admin")), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        mv = one(conn, "SELECT id, is_fixture, dataset_id FROM model_versions WHERE id = :id", {"id": model_id})
        if mv is None:
            raise QFError("NOT_FOUND", "model version not found")
        if mv["is_fixture"] or mv["dataset_id"] is None:
            raise QFError("INVALID_INPUT", "Fixture models have no locked test evaluation")
        done = one(
            conn, "SELECT id FROM evaluations WHERE model_version_id = :id AND kind = 'final_test'", {"id": model_id}
        )
        if done:
            raise QFError(
                "CONFLICT",
                "The locked test split was already evaluated for this model version",
                details={"evaluation_id": str(done["id"])},
            )
        pending = one(
            conn,
            "SELECT id FROM jobs WHERE kind = 'final_evaluate' AND status IN ('queued','running')"
            " AND payload->>'model_version_id' = :m",
            {"m": str(model_id)},
        )
        if pending:
            return {"job_id": str(pending["id"]), "status": "queued"}
        job_id = enqueue(
            conn,
            tenant_id=p.tenant_id,
            kind="final_evaluate",
            payload={"model_version_id": str(model_id)},
            created_by=p.user_id,
            max_attempts=2,
        )
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="final_evaluation.requested",
            target_type="model_version",
            target_id=model_id,
            request_id=request_id(request),
        )
    return {"job_id": str(job_id), "status": "queued"}
