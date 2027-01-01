from __future__ import annotations

import json
import uuid
from typing import Any

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from qf_contracts import MAX_DATASET_BYTES
from qf_core import audit
from qf_core.auth import Principal
from qf_core.canonical import sha256_hex
from qf_core.db import all_rows, one, tenant_tx
from qf_core.errors import QFError
from qf_core.jobs import enqueue
from qf_ml.data import PARSER_VERSION

from ..deps import engine, jsonable, principal, request_id, require

router = APIRouter(tags=["datasets"])

DATASET_COLS = (
    "id, name, status, content_sha256, byte_size, row_count, parser_version, source, manifest,"
    " validation_errors, created_at"
)


def _dataset_out(conn: Any, row: dict[str, Any]) -> dict[str, Any]:
    split = one(
        conn,
        "SELECT id, protocol, boundaries, counts, manifest_sha256 FROM split_manifests WHERE dataset_id = :d",
        {"d": row["id"]},
    )
    job = one(
        conn,
        "SELECT id, status, attempts, error FROM jobs WHERE kind = 'dataset_validate'"
        " AND payload->>'dataset_id' = :d ORDER BY created_at DESC LIMIT 1",
        {"d": str(row["id"])},
    )
    return jsonable({**row, "split_manifest": split, "validation_job": job})


@router.post("/datasets", status_code=202)
async def upload_dataset(
    request: Request,
    file: UploadFile = File(...),
    name: str = Form(..., max_length=120),
    source_url: str | None = Form(default=None, max_length=500),
    p: Principal = Depends(require("engineer")),
    eng: Engine = Depends(engine),
) -> JSONResponse:
    chunks, size = [], 0
    while chunk := await file.read(1 << 20):
        size += len(chunk)
        if size > MAX_DATASET_BYTES:
            raise QFError("INVALID_INPUT", f"Dataset exceeds the {MAX_DATASET_BYTES // (1024 * 1024)} MiB upload limit")
        chunks.append(chunk)
    raw = b"".join(chunks)
    if not raw:
        raise QFError("INVALID_INPUT", "Uploaded file is empty")
    digest = sha256_hex(raw)
    rid = request_id(request)
    with tenant_tx(eng, p.tenant_id) as conn:
        existing = one(conn, f"SELECT {DATASET_COLS} FROM datasets WHERE content_sha256 = :h", {"h": digest})
        if existing:
            return JSONResponse({**_dataset_out(conn, existing), "duplicate": True}, status_code=200)
        row = one(
            conn,
            f"""INSERT INTO datasets (tenant_id, name, status, content_sha256, byte_size, parser_version,
                                                  source, raw_csv, created_by)
                            VALUES (:t, :n, 'queued', :h, :s, :pv, CAST(:src AS jsonb), :raw, :u)
                            RETURNING {DATASET_COLS}""",
            {
                "t": p.tenant_id,
                "n": name,
                "h": digest,
                "s": size,
                "pv": PARSER_VERSION,
                "src": json.dumps({"source_url": source_url, "filename": file.filename}),
                "raw": raw,
                "u": p.user_id,
            },
        )
        assert row is not None
        enqueue(
            conn,
            tenant_id=p.tenant_id,
            kind="dataset_validate",
            payload={"dataset_id": str(row["id"])},
            created_by=p.user_id,
        )
        audit.record(
            conn,
            tenant_id=p.tenant_id,
            actor_id=p.user_id,
            action="dataset.uploaded",
            target_type="dataset",
            target_id=row["id"],
            request_id=rid,
            details={"sha256": digest, "bytes": size},
        )
        return JSONResponse(_dataset_out(conn, row), status_code=202)


@router.get("/datasets")
def list_datasets(p: Principal = Depends(principal), eng: Engine = Depends(engine)) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        rows = all_rows(conn, f"SELECT {DATASET_COLS} FROM datasets ORDER BY created_at DESC LIMIT 50")
        return {"items": [_dataset_out(conn, r) for r in rows]}


@router.get("/datasets/{dataset_id}")
def get_dataset(
    dataset_id: uuid.UUID, p: Principal = Depends(principal), eng: Engine = Depends(engine)
) -> dict[str, Any]:
    with tenant_tx(eng, p.tenant_id) as conn:
        row = one(conn, f"SELECT {DATASET_COLS} FROM datasets WHERE id = :id", {"id": dataset_id})
        if row is None:
            raise QFError("NOT_FOUND", "dataset not found")
        return _dataset_out(conn, row)
