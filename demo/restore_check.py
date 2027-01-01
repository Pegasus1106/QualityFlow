"""Reconcile a restored database + artifacts (run by deploy/scripts/restore-check.sh)."""

from __future__ import annotations

import csv
import json
import os
import sys
import time

from sqlalchemy import create_engine, text

from qf_core.artifacts import ArtifactIntegrityError, get_store
from qf_core.db import tenant_tx, worker_engine
from qf_ml.models import load_scorer


def main() -> int:
    admin = create_engine(os.environ["QF_RESTORE_ADMIN_URL"])
    expected = {r[0]: int(r[1]) for r in csv.reader(open(os.environ["QF_RESTORE_COUNTS"]))}
    report: dict = {
        "counts": {},
        "mismatches": [],
        "artifacts": {"verified": 0, "failed": []},
        "known_prediction": None,
    }
    with admin.connect() as c:
        for table, n in expected.items():
            got = c.execute(text(f"SELECT count(*) FROM {table}")).scalar()
            report["counts"][table] = {"expected": n, "restored": got}
            if got != n:
                report["mismatches"].append(table)
        models = c.execute(
            text("SELECT id, tenant_id, artifact_uri, artifact_sha256, algorithm FROM model_versions")
        ).all()
        pred = c.execute(
            text("""SELECT p.tenant_id, p.score, p.model_version_id, e.features FROM predictions p
                                 JOIN ingest_events e ON e.tenant_id = p.tenant_id AND e.event_id = p.event_id
                                 WHERE NOT p.fault_injected ORDER BY p.scored_at DESC LIMIT 1""")
        ).first()
        policies = c.execute(
            text("SELECT count(*) FROM release_heads h JOIN release_policies p ON p.id = h.policy_id")
        ).scalar()
    store = get_store()
    paths = {}
    for m in models:
        try:
            paths[str(m.id)] = (store.fetch(m.artifact_uri, m.artifact_sha256), m.algorithm)
            report["artifacts"]["verified"] += 1
        except ArtifactIntegrityError as exc:
            report["artifacts"]["failed"].append({"model_version_id": str(m.id), "error": str(exc)})
    if pred is not None and str(pred.model_version_id) in paths:
        path, algo = paths[str(pred.model_version_id)]
        rescored = float(load_scorer(path, algo).predict_proba([pred.features])[0])
        report["known_prediction"] = {
            "stored": pred.score,
            "rescored": rescored,
            "match": abs(rescored - pred.score) < 1e-9,
        }
    with tenant_tx(worker_engine(), str(pred.tenant_id) if pred else "00000000-0000-0000-0000-000000000000") as c:
        report["rls_app_path_ok"] = (
            c.execute(text("SELECT count(*) FROM model_versions")).scalar() > 0 if pred else None
        )
    report["active_policy_heads"] = policies
    report["duration_s"] = round(time.time() - int(os.environ.get("QF_RESTORE_STARTED", time.time())), 1)
    ok = (
        not report["mismatches"]
        and not report["artifacts"]["failed"]
        and (report["known_prediction"] is None or report["known_prediction"]["match"])
    )
    report["result"] = "PASS" if ok else "FAIL"
    print(json.dumps(report, indent=2, default=str))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
