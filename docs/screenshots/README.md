# Screenshots

Captured 2027-01-01 from the local stack (Kafka delivery, MLflow, observability profile) after `demo.walkthrough`.
Regenerate with a running, seeded stack:

    cd apps/web && QF_SCREENSHOTS=1 QF_WEB_URL=http://127.0.0.1:5173 \
      QF_MLFLOW_RUN_URL="http://127.0.0.1:5000/#/experiments/1/runs/<run-id>" npx playwright test e2e/screenshots.spec.ts

The AWS session was verified with logs and JSON reports ([../evidence/aws](../evidence/aws/README.md)); no screenshots
were taken there before teardown.

| File | Shows |
| --- | --- |
| [01-login.png](01-login.png) | Seeded demo accounts, SIMULATED DATA badge |
| [02-overview.png](02-overview.png) | Backlog, receipts, DLQ alert, active policy (generation 3 after rollback), label coverage 0% so no quality verdict, paid LLM disabled |
| [03-datasets.png](03-datasets.png) | AI4I manifest, SHA-256, license, excluded columns, blocked split counts with locked test |
| [04-live-receipt.png](04-live-receipt.png) | Durable receipt: pinned model, generation/cohort, score, end-to-end latency, trace ID |
| [05-live-validation-error.png](05-live-validation-error.png) | `INVALID_INPUT` naming the rejected `machine_failure` key; nothing accepted |
| [06-predictions.png](06-predictions.png) | Prediction history with run, generation, cohort, delayed labels, demo-fault markers |
| [07-models-comparison.png](07-models-comparison.png) | Baseline vs candidate: counts, CIs, gates (baseline inconclusive), segments (type H warning), calibration, limitations |
| [08-releases.png](08-releases.png) | Policy history 0→3, assistant-drafted rollback (active), stale competing approval, rolled-back canary, digest binding |
| [09-incident-investigation.png](09-incident-investigation.png) | Detector evidence; FIXTURE assistant with cited evidence IDs, missing labels called out, draft rollback |
| [10-audit.png](10-audit.png) | Append-only audit trail (user / system / assistant actors) |
| [11-viewer-read-only.png](11-viewer-read-only.png) | Viewer role cannot submit |
| [12-grafana-operations.png](12-grafana-operations.png) | Admission, outbox, API p95, consumer lag, scoring by cohort, end-to-end p95 |
| [13-mlflow-registry.png](13-mlflow-registry.png) | Registered models (logreg, hgb, rf) in MLflow (operator-only) |
| [14-mlflow-run.png](14-mlflow-run.png) | Training run with QualityFlow provenance tags (job, lease generation, dataset/split/artifact hashes, code version) |
