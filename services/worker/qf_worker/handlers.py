"""Job handlers. Each writes its authoritative effects in the same transaction as the fenced
``jobs.complete`` call, so an expired lease holder can never publish a result."""

from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Engine, text

from qf_agent.investigate import run_investigation
from qf_core import audit, jobs
from qf_core.artifacts import get_store
from qf_core.auth import Principal
from qf_core.db import all_rows, one, scalar, tenant_tx
from qf_core.errors import QFError
from qf_core.ingest import accept_event, enqueue_outbox
from qf_core.settings import get_settings
from qf_core.telemetry import log, tracer
from qf_ml.data import EXCLUDED_COLUMNS, FEATURE_COLUMNS, PARSER_VERSION, SPLIT_PROTOCOL, TARGET_COLUMN, parse_ai4i_csv
from qf_ml.evaluate import evaluate_gates
from qf_ml.train import evaluate_locked_test, train_and_evaluate

from .faults import crash_point

logger = logging.getLogger("qf.jobs")
REPLAY_NS = uuid.UUID("5b0b7a2e-6f0e-4d1a-9d0c-6a1f3c3e9b11")
AI4I_LICENSE = {
    "name": "CC BY 4.0",
    "url": "https://creativecommons.org/licenses/by/4.0/",
    "attribution": "Matzka, S. (2020). AI4I 2020 Predictive Maintenance Dataset. UCI Machine Learning "
    "Repository. https://doi.org/10.24432/C5HS5C",
}


class Heartbeat:
    """Background heartbeat; handlers check ``lost`` at checkpoints and stop if the lease is gone."""

    def __init__(self, engine: Engine, lease: jobs.Lease):
        self.engine, self.lease = engine, lease
        self.lost = False
        self.progress: dict[str, Any] | None = None
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        s = get_settings()
        while not self._stop.wait(s.job_heartbeat_s):
            try:
                jobs.heartbeat(self.engine, self.lease, s.job_lease_s, self.progress)
            except jobs.LeaseLost:
                self.lost = True
                return
            except Exception as exc:  # noqa: BLE001 - transient DB error; lease may still be valid
                log(logger, logging.WARNING, "heartbeat failed", error=str(exc)[:200])

    def __enter__(self) -> Heartbeat:
        self._t.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()

    def check(self) -> None:
        if self.lost:
            raise jobs.LeaseLost(f"lease lost for job {self.lease.job_id}")


# ---------------------------------------------------------------- dataset validation


def dataset_validate(engine: Engine, lease: jobs.Lease) -> dict[str, Any]:
    tenant = str(lease.tenant_id)
    ds_id = lease.payload["dataset_id"]
    with tenant_tx(engine, tenant) as conn:
        ds = one(
            conn, "SELECT raw_csv, content_sha256, source FROM datasets WHERE id = CAST(:id AS uuid)", {"id": ds_id}
        )
        if ds is None:
            raise QFError("NOT_FOUND", "dataset vanished")
        conn.execute(text("UPDATE datasets SET status = 'validating' WHERE id = CAST(:id AS uuid)"), {"id": ds_id})
    res = parse_ai4i_csv(bytes(ds["raw_csv"]))
    with tenant_tx(engine, tenant) as conn:
        jobs.assert_lease(conn, lease)
        if not res.ok:
            conn.execute(
                text(
                    "UPDATE datasets SET status = 'invalid', validation_errors = CAST(:e AS jsonb),"
                    " row_count = :n WHERE id = CAST(:id AS uuid)"
                ),
                {
                    "id": ds_id,
                    "n": len(res.features) + res.error_count,
                    "e": json.dumps({"error_count": res.error_count, "errors": res.errors}),
                },
            )
            result = {"status": "invalid", "error_count": res.error_count}
        else:
            conn.execute(
                text(
                    "INSERT INTO dataset_rows (tenant_id, dataset_id, source_row, features)"
                    " VALUES (:t, CAST(:d AS uuid), :r, CAST(:f AS jsonb))"
                ),
                [{"t": tenant, "d": ds_id, "r": i, "f": json.dumps(f)} for i, f in enumerate(res.features)],
            )
            conn.execute(
                text(
                    "INSERT INTO dataset_labels (tenant_id, dataset_id, source_row, machine_failure)"
                    " VALUES (:t, CAST(:d AS uuid), :r, :y)"
                ),
                [{"t": tenant, "d": ds_id, "r": i, "y": y} for i, y in enumerate(res.labels)],
            )
            from qf_ml.train import build_split_manifest

            split = build_split_manifest(ds["content_sha256"], res.labels)
            source = ds["source"] or {}
            is_ai4i = (
                "ai4i" in (source.get("source_url") or "").lower() or "ai4i" in (source.get("filename") or "").lower()
            )
            pos = sum(res.labels)
            manifest = {
                "dataset_sha256": ds["content_sha256"],
                "parser_version": PARSER_VERSION,
                "rows": len(res.features),
                "feature_columns": FEATURE_COLUMNS,
                "target_column": TARGET_COLUMN,
                "excluded_columns": list(EXCLUDED_COLUMNS),
                "ignored_columns_present": res.ignored_columns,
                "class_counts": {"positive": pos, "negative": len(res.labels) - pos},
                "license": AI4I_LICENSE if is_ai4i else {"name": "unverified", "note": "record the license manually"},
                "synthetic": True,
                "validated_at": datetime.now(UTC).isoformat(),
            }
            conn.execute(
                text(
                    "UPDATE datasets SET status = 'valid', row_count = :n, manifest = CAST(:m AS jsonb),"
                    " validation_errors = NULL WHERE id = CAST(:id AS uuid)"
                ),
                {"id": ds_id, "n": len(res.features), "m": json.dumps(manifest)},
            )
            conn.execute(
                text("""INSERT INTO split_manifests (tenant_id, dataset_id, protocol, boundaries, counts,
                                     manifest_sha256) VALUES (:t, CAST(:d AS uuid), :p, CAST(:b AS jsonb),
                                     CAST(:c AS jsonb), :h) ON CONFLICT (dataset_id, protocol) DO NOTHING"""),
                {
                    "t": tenant,
                    "d": ds_id,
                    "p": SPLIT_PROTOCOL,
                    "b": json.dumps(split["boundaries"]),
                    "c": json.dumps(split["counts"]),
                    "h": split["sha256"],
                },
            )
            result = {"status": "valid", "rows": len(res.features), "split_counts": split["counts"]}
        audit.record(
            conn,
            tenant_id=tenant,
            actor_kind="system",
            action="dataset.validated",
            target_type="dataset",
            target_id=ds_id,
            outcome=str(result["status"]),
            details=result,
        )
        jobs.complete(conn, lease, result)
    return result


def _load_dataset(engine: Engine, tenant: str, ds_id: str) -> tuple[dict[str, Any], list[dict[str, Any]], list[int]]:
    with tenant_tx(engine, tenant) as conn:
        ds = one(conn, "SELECT id, content_sha256, status FROM datasets WHERE id = CAST(:id AS uuid)", {"id": ds_id})
        if ds is None or ds["status"] != "valid":
            raise QFError("INVALID_INPUT", "dataset is not valid")
        rows = all_rows(
            conn,
            """SELECT r.features, l.machine_failure FROM dataset_rows r
                                 JOIN dataset_labels l ON l.dataset_id = r.dataset_id AND l.source_row = r.source_row
                                 WHERE r.dataset_id = CAST(:id AS uuid) ORDER BY r.source_row""",
            {"id": ds_id},
        )
    return ds, [r["features"] for r in rows], [int(r["machine_failure"]) for r in rows]


# ---------------------------------------------------------------- training


def _baseline_report(conn: Any, exclude_name: str) -> tuple[str | None, dict[str, Any] | None]:
    """Baseline = current non-fixture champion; otherwise the most recent trained logistic-regression model."""
    row = one(
        conn,
        """SELECT m.id, e.report FROM release_heads h JOIN release_policies p ON p.id = h.policy_id
                       JOIN model_versions m ON m.id = p.champion_version_id
                       JOIN LATERAL (SELECT report FROM evaluations
                                     WHERE model_version_id = m.id AND kind = 'validation'
                                     ORDER BY created_at DESC LIMIT 1) e ON true
                       WHERE NOT m.is_fixture""",
    )
    if row is None:
        row = one(
            conn,
            """SELECT m.id, e.report FROM model_versions m
                           JOIN LATERAL (SELECT report FROM evaluations WHERE model_version_id = m.id
                                         AND kind = 'validation' ORDER BY created_at DESC LIMIT 1) e ON true
                           WHERE m.algorithm = 'logreg' AND NOT m.is_fixture AND m.name <> :n
                           ORDER BY m.created_at DESC LIMIT 1""",
            {"n": exclude_name},
        )
    return (str(row["id"]), row["report"]) if row else (None, None)


def _mlflow_log(tenant_slug: str, model_name: str, tr: Any, job_id: str, gen: int) -> dict[str, str | None]:
    uri = get_settings().mlflow_tracking_uri
    if not uri:
        return {"run_id": None, "model_name": None, "version": None}
    import mlflow
    from mlflow.tracking import MlflowClient

    mlflow.set_tracking_uri(uri)
    mlflow.set_experiment(f"qualityflow-{tenant_slug}")
    reg_name = f"qualityflow-{tenant_slug}-{model_name}"
    with mlflow.start_run(run_name=f"{model_name}-{job_id[:8]}-g{gen}") as run:
        mlflow.set_tags(
            {
                "qf.job_id": job_id,
                "qf.lease_generation": str(gen),
                "qf.dataset_sha256": tr.provenance["dataset_sha256"],
                "qf.split_manifest_sha256": tr.provenance["split_manifest_sha256"],
                "qf.code_version": tr.provenance["code_version"],
                "qf.artifact_sha256": tr.artifact_sha256,
            }
        )
        mlflow.log_params(
            {
                **{f"param.{k}": v for k, v in tr.params.items()},
                "algorithm": tr.algorithm,
                "seed": tr.provenance["seed"],
                "threshold": round(tr.threshold, 6),
            }
        )
        rep = tr.validation_report
        mlflow.log_metrics(
            {
                k: float(rep[k])
                for k in ("pr_auc", "roc_auc", "brier", "precision", "recall", "f1")
                if rep.get(k) is not None
            }
        )
        mlflow.log_artifact(tr.artifact_path, artifact_path="model")
        client = MlflowClient(uri, uri)
        try:
            client.create_registered_model(reg_name)
        except Exception:  # noqa: BLE001,S110 - already exists
            pass
        mv = client.create_model_version(
            reg_name, f"{run.info.artifact_uri}/model", run.info.run_id, tags={"qf.artifact_sha256": tr.artifact_sha256}
        )
    return {"run_id": run.info.run_id, "model_name": reg_name, "version": str(mv.version)}


def train(engine: Engine, lease: jobs.Lease) -> dict[str, Any]:
    tenant = str(lease.tenant_id)
    p = lease.payload
    ds, feats, labels = _load_dataset(engine, tenant, p["dataset_id"])
    with Heartbeat(engine, lease) as hb, tempfile.TemporaryDirectory() as tmp:
        hb.progress = {"stage": "fitting"}
        tr = train_and_evaluate(
            feats,
            labels,
            algorithm=p["algorithm"],
            seed=int(p["seed"]),
            dataset_sha256=ds["content_sha256"],
            out_dir=tmp,
            max_candidates=int(p.get("max_candidates", 4)),
        )
        hb.check()
        crash_point("train_after_fit_before_publish")
        hb.progress = {"stage": "publishing artifact"}
        attempt = f"{lease.job_id}-g{lease.generation}"  # distinct immutable key per attempt
        key = f"tenants/{tenant}/models/{p['model_name']}/attempts/{attempt}/{tr.artifact_sha256}.joblib"
        store = get_store()
        uri = store.put_file(tr.artifact_path, key)
        store.fetch(uri, tr.artifact_sha256)  # verify before any reference is published
        with tenant_tx(engine, tenant) as conn:
            slug = one(conn, "SELECT slug FROM tenants WHERE id = :t", {"t": tenant})
        ml = _mlflow_log(slug["slug"] if slug else tenant, p["model_name"], tr, str(lease.job_id), lease.generation)
        hb.check()
        with tenant_tx(engine, tenant) as conn:
            jobs.assert_lease(conn, lease)
            split = one(
                conn,
                "SELECT id FROM split_manifests WHERE dataset_id = CAST(:d AS uuid) AND protocol = :p",
                {"d": p["dataset_id"], "p": SPLIT_PROTOCOL},
            )
            version = int(
                scalar(
                    conn,
                    "SELECT COALESCE(max(version), 0) + 1 FROM model_versions WHERE name = :n",
                    {"n": p["model_name"]},
                )
            )
            feature_schema = {
                "allowlist": list(FEATURE_COLUMNS.values()),
                "training_ranges": tr.validation_report["training_ranges"],
            }
            mv = one(
                conn,
                """INSERT INTO model_versions (tenant_id, name, version, algorithm, is_fixture, artifact_uri,
                                  artifact_sha256, threshold, feature_schema, params, provenance, dataset_id,
                                  split_manifest_id, training_job_id, mlflow_run_id, mlflow_model_name,
                                  mlflow_model_version)
                              VALUES (:t, :n, :v, :a, false, :u, :h, :th, CAST(:fs AS jsonb), CAST(:pa AS jsonb),
                                      CAST(:pr AS jsonb), CAST(:d AS uuid), :s, :j, :mr, :mn, :mvn) RETURNING id""",
                {
                    "t": tenant,
                    "n": p["model_name"],
                    "v": version,
                    "a": tr.algorithm,
                    "u": uri,
                    "h": tr.artifact_sha256,
                    "th": tr.threshold,
                    "fs": json.dumps(feature_schema),
                    "pa": json.dumps(tr.params),
                    "pr": json.dumps({**tr.provenance, "search": tr.search}),
                    "d": p["dataset_id"],
                    "s": split["id"] if split else None,
                    "j": lease.job_id,
                    "mr": ml["run_id"],
                    "mn": ml["model_name"],
                    "mvn": ml["version"],
                },
            )
            assert mv is not None
            base_id, base_rep = _baseline_report(conn, p["model_name"])
            traceable = tr.provenance["code_version"] != "unknown" and bool(split)
            verdict, gates = evaluate_gates(tr.validation_report, base_rep if base_id else None, True, traceable)
            ev = one(
                conn,
                """INSERT INTO evaluations (tenant_id, model_version_id, baseline_model_version_id, kind,
                                  verdict, report, gates) VALUES (:t, :m, :b, 'validation', :v, CAST(:r AS jsonb),
                                  CAST(:g AS jsonb)) RETURNING id""",
                {
                    "t": tenant,
                    "m": mv["id"],
                    "b": base_id,
                    "v": verdict,
                    "r": json.dumps(tr.validation_report, default=float),
                    "g": json.dumps(gates),
                },
            )
            result = {
                "model_version_id": str(mv["id"]),
                "name": p["model_name"],
                "version": version,
                "evaluation_id": str(ev["id"]) if ev else None,
                "verdict": verdict,
                "artifact_sha256": tr.artifact_sha256,
                "mlflow": ml,
            }
            audit.record(
                conn,
                tenant_id=tenant,
                actor_kind="system",
                action="model.registered",
                target_type="model_version",
                target_id=mv["id"],
                details=result,
            )
            jobs.complete(conn, lease, result)
    return result


def final_evaluate(engine: Engine, lease: jobs.Lease) -> dict[str, Any]:
    tenant = str(lease.tenant_id)
    mid = lease.payload["model_version_id"]
    with tenant_tx(engine, tenant) as conn:
        mv = one(conn, "SELECT * FROM model_versions WHERE id = CAST(:id AS uuid)", {"id": mid})
    if mv is None or mv["dataset_id"] is None:
        raise QFError("INVALID_INPUT", "model version has no dataset")
    _ds, feats, labels = _load_dataset(engine, tenant, str(mv["dataset_id"]))
    path = get_store().fetch(mv["artifact_uri"], mv["artifact_sha256"])
    rep = evaluate_locked_test(
        path, mv["algorithm"], feats, labels, float(mv["threshold"]), int(mv["provenance"].get("seed", 0))
    )
    with tenant_tx(engine, tenant) as conn:
        jobs.assert_lease(conn, lease)
        base = one(
            conn,
            """SELECT e.model_version_id, e.report FROM evaluations e JOIN model_versions m
                            ON m.id = e.model_version_id WHERE e.kind = 'final_test' AND m.algorithm = 'logreg'
                            AND e.model_version_id <> CAST(:m AS uuid) ORDER BY e.created_at DESC LIMIT 1""",
            {"m": mid},
        )
        verdict, gates = evaluate_gates(rep, base["report"] if base else None, True, True)
        ev = one(
            conn,
            """INSERT INTO evaluations (tenant_id, model_version_id, baseline_model_version_id, kind, verdict,
                              report, gates) VALUES (:t, CAST(:m AS uuid), :b, 'final_test', :v, CAST(:r AS jsonb),
                              CAST(:g AS jsonb)) RETURNING id""",
            {
                "t": tenant,
                "m": mid,
                "b": base["model_version_id"] if base else None,
                "v": verdict,
                "r": json.dumps(rep, default=float),
                "g": json.dumps(gates),
            },
        )
        result = {"evaluation_id": str(ev["id"]) if ev else None, "verdict": verdict}
        audit.record(
            conn,
            tenant_id=tenant,
            actor_kind="system",
            action="final_evaluation.completed",
            target_type="model_version",
            target_id=mid,
            details=result,
        )
        jobs.complete(conn, lease, result)
    return result


# ---------------------------------------------------------------- replay and backfill


def replay(engine: Engine, lease: jobs.Lease) -> dict[str, Any]:
    tenant = str(lease.tenant_id)
    p = lease.payload
    start, end, rate, devices = int(p["start_row"]), int(p["end_row"]), float(p["rate_per_s"]), int(p["devices"])
    with tenant_tx(engine, tenant) as conn:
        rows = all_rows(
            conn,
            """SELECT r.source_row, r.features, l.machine_failure FROM dataset_rows r
                                 JOIN dataset_labels l ON l.dataset_id = r.dataset_id AND l.source_row = r.source_row
                                 WHERE r.dataset_id = CAST(:d AS uuid) AND r.source_row >= :s AND r.source_row < :e
                                 ORDER BY r.source_row""",
            {"d": p["dataset_id"], "s": start, "e": end},
        )
        ds = one(conn, "SELECT content_sha256 FROM datasets WHERE id = CAST(:d AS uuid)", {"d": p["dataset_id"]})
        job = one(conn, "SELECT created_at FROM jobs WHERE id = :j", {"j": lease.job_id})
    base_time = job["created_at"] if job else datetime.now(UTC)
    ledger: dict[str, Any] = {
        "offered": 0,
        "accepted": 0,
        "duplicate": 0,
        "rejected": {},
        "labels_written": 0,
        "timestamps": "simulated event time",
        "dataset_sha256": ds["content_sha256"] if ds else None,
    }
    accepted_ids: list[tuple[str, int]] = []
    interval = 1.0 / rate
    next_at = time.monotonic()
    with Heartbeat(engine, lease) as hb:
        for r in rows:
            hb.check()
            eid = str(uuid.uuid5(REPLAY_NS, f"{lease.job_id}:{r['source_row']}"))
            doc = {
                "schema_version": 1,
                "event_id": eid,
                "device_id": f"sim-device-{r['source_row'] % devices:04d}",
                "observed_at": (base_time + timedelta(seconds=r["source_row"] - start)).isoformat(),
                "dataset_version": f"ai4i-{(ds or {}).get('content_sha256', '')[:12]}",
                "features": r["features"],
            }
            ledger["offered"] += 1
            while True:
                try:
                    with tracer().start_as_current_span("replay.submit") as span:
                        ctx = span.get_span_context()
                        carrier: dict[str, str] = {}
                        from opentelemetry.propagate import inject

                        inject(carrier)
                        with tenant_tx(engine, tenant) as conn:
                            _, dup = accept_event(
                                conn,
                                tenant_id=tenant,
                                actor_id=p.get("requested_by"),
                                doc=doc,
                                request_id=f"replay-{lease.job_id}",
                                trace_id=f"{ctx.trace_id:032x}",
                                traceparent=carrier.get("traceparent"),
                                source="replay",
                                replay_job_id=str(lease.job_id),
                            )
                    ledger["duplicate" if dup else "accepted"] += 1
                    accepted_ids.append((eid, int(r["machine_failure"])))
                    break
                except QFError as exc:
                    if exc.code in ("BACKLOG_LIMIT", "QUOTA_EXCEEDED"):
                        hb.progress = {**ledger, "waiting": exc.code}
                        time.sleep(min(exc.retry_after_s or 5, 10))
                        hb.check()
                        continue
                    ledger["rejected"][exc.code] = ledger["rejected"].get(exc.code, 0) + 1
                    break
            hb.progress = dict(ledger)
            next_at += interval
            delay = next_at - time.monotonic()
            if delay > 0:
                time.sleep(delay)
        if p.get("labels") == "after_replay" and accepted_ids:
            with tenant_tx(engine, tenant) as conn:
                conn.execute(
                    text("""INSERT INTO labels (tenant_id, event_id, label, label_version, source)
                                     VALUES (:t, CAST(:e AS uuid), :l, 1, 'ai4i-replay')
                                     ON CONFLICT (tenant_id, event_id, label_version) DO NOTHING"""),
                    [{"t": tenant, "e": e, "l": y} for e, y in accepted_ids],
                )
            ledger["labels_written"] = len(accepted_ids)
        with tenant_tx(engine, tenant) as conn:
            audit.record(
                conn,
                tenant_id=tenant,
                actor_kind="system",
                action="replay.completed",
                target_type="job",
                target_id=lease.job_id,
                details=ledger,
            )
            jobs.complete(conn, lease, ledger)
    return ledger


def backfill(engine: Engine, lease: jobs.Lease) -> dict[str, Any]:
    tenant = str(lease.tenant_id)
    p = lease.payload
    assigned = 0
    with tenant_tx(engine, tenant) as conn:
        jobs.assert_lease(conn, lease)
        gen = one(conn, "SELECT generation FROM release_heads WHERE tenant_id = :t", {"t": tenant})
        events = all_rows(
            conn,
            """SELECT a.event_id, e.device_id, e.payload_hash FROM processing_assignments a
                                   JOIN ingest_events e ON e.tenant_id = a.tenant_id AND e.event_id = a.event_id
                                   WHERE a.processing_run_id = CAST(:src AS uuid)
                                     AND (NOT CAST(:of AS boolean) OR a.status = 'failed')
                                   ORDER BY a.created_at LIMIT :l""",
            {"src": p["source_run_id"], "of": bool(p.get("only_failed")), "l": int(p["event_limit"])},
        )
        for ev in events:
            ins = one(
                conn,
                """INSERT INTO processing_assignments (tenant_id, processing_run_id, event_id,
                                   model_version_id, policy_generation, cohort)
                               VALUES (:t, CAST(:r AS uuid), :e, CAST(:m AS uuid), :g, 'pinned')
                               ON CONFLICT (tenant_id, processing_run_id, event_id) DO NOTHING RETURNING id""",
                {
                    "t": tenant,
                    "r": p["processing_run_id"],
                    "e": ev["event_id"],
                    "m": p["model_version_id"],
                    "g": gen["generation"] if gen else 0,
                },
            )
            if ins:
                enqueue_outbox(
                    conn,
                    tenant_id=tenant,
                    event_id=str(ev["event_id"]),
                    device_id=ev["device_id"],
                    payload_hash=ev["payload_hash"],
                    run_id=p["processing_run_id"],
                    assignment_id=str(ins["id"]),
                    model_version_id=p["model_version_id"],
                    generation=gen["generation"] if gen else 0,
                    traceparent=None,
                )
                assigned += 1
        result = {"processing_run_id": p["processing_run_id"], "assigned": assigned, "candidates": len(events)}
        audit.record(
            conn,
            tenant_id=tenant,
            actor_kind="system",
            action="backfill.assigned",
            target_type="processing_run",
            target_id=p["processing_run_id"],
            details=result,
        )
        jobs.complete(conn, lease, result)
    return result


# ---------------------------------------------------------------- investigation


def investigate(engine: Engine, lease: jobs.Lease) -> dict[str, Any]:
    tenant = str(lease.tenant_id)
    p = lease.payload
    with tenant_tx(engine, tenant) as conn:
        who = one(
            conn,
            """SELECT u.id, u.username, m.role, t.slug FROM users u JOIN memberships m ON m.user_id = u.id
                           JOIN tenants t ON t.id = m.tenant_id WHERE u.id = CAST(:u AS uuid) AND m.tenant_id = :t""",
            {"u": p["requested_by"], "t": tenant},
        )
        conn.execute(
            text("UPDATE investigations SET status = 'running' WHERE id = CAST(:i AS uuid)"),
            {"i": p["investigation_id"]},
        )
    if who is None or who["role"] not in ("engineer", "admin"):
        raise QFError("FORBIDDEN", "requester no longer has engineer access")
    principal = Principal(
        user_id=who["id"],
        username=who["username"],
        tenant_id=uuid.UUID(tenant),
        tenant_slug=who["slug"],
        role="engineer",
    )  # assistant proposals never exceed engineer scope
    try:
        result = run_investigation(engine, principal, p["incident_id"], p["investigation_id"])
        status = "succeeded"
    except QFError as exc:
        result = {
            "summary": f"Investigation stopped: {exc.message}",
            "error": exc.code,
            "abstained": True,
            "observations": [],
            "hypotheses": [],
            "missing_evidence": [],
            "proposed_next_steps": [],
        }
        status = "failed"
    with tenant_tx(engine, tenant) as conn:
        jobs.assert_lease(conn, lease)
        conn.execute(
            text("""UPDATE investigations SET status = :s, result = CAST(:r AS jsonb),
                                 tool_calls = CAST(:tc AS jsonb), usage = CAST(:u AS jsonb)
                                 WHERE id = CAST(:i AS uuid)"""),
            {
                "s": status,
                "r": json.dumps(result, default=str),
                "tc": json.dumps(result.get("tool_calls", [])),
                "u": json.dumps(result.get("usage")),
                "i": p["investigation_id"],
            },
        )
        conn.execute(
            text("UPDATE incidents SET timeline = timeline || CAST(:tl AS jsonb) WHERE id = CAST(:id AS uuid)"),
            {
                "id": p["incident_id"],
                "tl": json.dumps(
                    [
                        {
                            "at": datetime.now(UTC).isoformat(),
                            "event": f"investigation {status}",
                            "provider": result.get("provider"),
                        }
                    ]
                ),
            },
        )
        audit.record(
            conn,
            tenant_id=tenant,
            actor_id=who["id"],
            actor_kind="assistant",
            action="investigation.completed",
            target_type="incident",
            target_id=p["incident_id"],
            outcome=status,
            details={
                "provider": result.get("provider"),
                "tool_calls": len(result.get("tool_calls", [])),
                "denied": len(result.get("denied_tool_calls", [])),
            },
        )
        jobs.complete(conn, lease, {"status": status, "investigation_id": p["investigation_id"]})
    return {"status": status}


HANDLERS = {
    "dataset_validate": dataset_validate,
    "train": train,
    "final_evaluate": final_evaluate,
    "replay": replay,
    "backfill": backfill,
    "investigate": investigate,
}

RETRYABLE_CODES = {"DEPENDENCY_UNAVAILABLE", "MODEL_UNAVAILABLE"}


def run(engine: Engine, lease: jobs.Lease) -> None:
    from qf_core.telemetry import JOB_LEASE_LOST, JOBS_TOTAL

    handler = HANDLERS[lease.kind]
    with tracer().start_as_current_span(f"job.{lease.kind}") as span:
        span.set_attribute("job.id", str(lease.job_id))
        span.set_attribute("job.lease_generation", lease.generation)
        try:
            handler(engine, lease)
            JOBS_TOTAL.labels(lease.kind, "succeeded").inc()
        except jobs.LeaseLost as exc:
            JOB_LEASE_LOST.labels(lease.kind).inc()
            log(
                logger,
                logging.WARNING,
                "lease lost; abandoning without publishing",
                job_id=str(lease.job_id),
                error=str(exc),
            )
        except QFError as exc:
            JOBS_TOTAL.labels(lease.kind, "failed").inc()
            jobs.fail(engine, lease, {"code": exc.code, "message": exc.message}, exc.code in RETRYABLE_CODES)
        except Exception as exc:
            JOBS_TOTAL.labels(lease.kind, "error").inc()
            log(
                logger,
                logging.ERROR,
                "job handler error",
                job_id=str(lease.job_id),
                kind=lease.kind,
                error=f"{type(exc).__name__}: {exc}"[:500],
            )
            jobs.fail(
                engine,
                lease,
                {"code": "HANDLER_ERROR", "message": f"{type(exc).__name__}: {exc}"[:500]},
                retryable=lease.kind in ("dataset_validate", "backfill", "replay"),
            )
            if os.environ.get("QF_RAISE_JOB_ERRORS") == "1":
                raise
