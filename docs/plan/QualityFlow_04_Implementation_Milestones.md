# 04 — Implementation milestones and delivery plan

## 1. Estimate and critical path

This is a part-time solo-engineer estimate for someone already comfortable with Python, AWS, Docker, and application development. It includes learning and integration but assumes no custom ML research or enterprise procurement. Track actual hours and revise estimates after every milestone.

| Milestone | Hours | Dependency | Exit demonstration |
| --- | ---: | --- | --- |
| M0 — Contracts and toolchain | 8–12 | None | Validated dataset manifest and executable project skeleton |
| M1 — Working vertical slice | 18–24 | M0 | Upload, predict, inspect through the UI |
| M2 — Reliable streaming | 20–28 | M1 | Duplicate/crash/replay behavior demonstrated |
| M3 — MLflow and evaluation | 18–24 | M1; integrate M2 before exit | Reproducible baseline/candidate comparison |
| M4 — Observability and recovery | 16–22 | M2, M3 | Trace a failure, restore backup, publish measured results |
| M5 — AWS and Ansible | 18–26 | M4 | Recreate cloud lab and show idempotent configuration |
| M6 — Releases and assistant | 20–28 | M3, M4; local work can precede M5 | Approve canary, investigate, approve rollback |
| M7 — Demo and evidence | 10–16 | M5, M6 | Fresh-start demo, workshop, report, and cleanup |
| **Total** | **128–180** | | |
| **With 25% contingency** | **160–225** | | |

At 20 hours per week, reserve approximately 8–12 weeks including contingency. At 10 hours per week, expect roughly 16–23 weeks. M0–M4 form an 80–110 hour local platform that remains useful if AWS or live LLM access is delayed.

## 2. M0 — Contracts, dataset, and reproducibility

**Work packages**

- QF-001: Create monorepo structure, contribution instructions, formatter/linter/type-check configuration, and a minimal CI workflow.
- QF-002: Select compatible pinned dependencies and container images; confirm the full-profile memory/disk assumptions with a startup spike.
- QF-003: Download and inspect AI4I; document license, feature allowlist, target, exclusions, split protocol, and checksums.
- QF-004: Commit JSON Schemas/OpenAPI draft and examples for events, predictions, evaluations, proposals, and typed errors.
- QF-005: Write initial threat model and architecture decisions: durable acceptance, tenant boundary, single-host limitations, no paid calls by default.

**Acceptance:** A clean checkout can run format/type/unit smoke checks. Invalid event examples fail schema validation. Split counts and hashes are reproducible. No target-derived field enters the feature list. A dependency/version matrix and secrets-free example environment file are committed.

**Evidence:** `docs/evidence/m0-environment.md`, dataset manifest, schema fixtures, first CI run. These are planned repository artifacts, not files supplied with this plan.

**Stop rule:** Resolve package conflicts and dataset leakage before UI or infrastructure expansion.

## 3. M1 — First full-stack workflow

**Work packages**

- QF-010: Add Alembic migrations, tenant/users/roles, RLS, dataset/event/job/prediction tables, and transactional request context.
- QF-011: Implement bounded CSV upload/validation and durable PostgreSQL jobs with leases, heartbeats, and recoverable attempts.
- QF-012: Implement an in-process baseline scorer behind a small prediction interface. Use a clearly marked fixture until real fitting is ready.
- QF-013: Build UI screens for login, dataset status, event submission, receipt status, and prediction history.
- QF-014: Add same-ID/same-content and same-ID/different-content behavior, typed errors, pagination, and initial audit records.
- QF-015: Add unit/integration tests and two browser journeys: successful ingestion and an actionable validation failure.

**Acceptance:** UI-to-database workflow works without Kafka or AWS. A 202 receipt survives an API restart. An expired job lease is recovered safely. Cross-tenant reads/writes are rejected, including after pooled-connection reuse. Viewer cannot invoke engineer/admin operations.

**Evidence:** Short local screencast, schema/migration snapshot, integration report, sample request/response documentation.

**Stop rule:** Do not add Kafka to disguise an unreliable synchronous workflow or unclear schema.

## 4. M2 — Kafka, outbox, and replay

**Work packages**

- QF-020: Add KRaft broker, topics, consumer group, partition keys, retention, and health checks to a streaming Compose profile.
- QF-021: Move accepted events through transactional outbox → relay → Kafka → scorer. Persist fixed processing assignments.
- QF-022: Implement manual contiguous offset commits, database deduplication, DLQ handling, and exponential backoff with jitter.
- QF-023: Add bounded replay jobs and independent processing-run history. Add delayed-label import without exposing labels to inference.
- QF-024: Surface pending outbox age, lag, receipt progress, and backpressure in API/UI.
- QF-025: Automate crash tests for publish/mark and database/offset windows.

**Acceptance:** Repeating an event produces one canonical receipt. Replaying the same processing run does not duplicate prediction rows. A new backfill run preserves prior results. Killing a worker after its database commit recovers without duplicate stored effects. Kafka downtime queues durable work up to the explicit limit; admission then rejects visibly. DLQ failure does not advance the poison record's offset.

**Evidence:** Delivery-semantics ADR, failure timeline, offset/prediction reconciliation report, replay manifest.

**Stop rule:** Keep the delivery claim limited to the defined at-least-once/idempotent contract. Do not increase the advertised throughput until crash-window and reconciliation tests pass.

## 5. M3 — MLflow, model comparison, and provenance

**Work packages**

- QF-030: Add MLflow with separate PostgreSQL database/user and local artifact storage adapter.
- QF-031: Train logistic regression and one bounded tree-based candidate using train-only preprocessing and validation-selected settings.
- QF-032: Record runs, manifests, artifact hashes, numbered model versions, and complete evaluation reports.
- QF-033: Build comparison UI with counts, uncertainty, segment warnings, serving results, and gate explanations.
- QF-034: Add artifact verification/loading, warmup, missing-artifact behavior, and immutable model-version assignment.
- QF-035: Add leakage, reproducibility, registry-alias mutation, invalid-input, and failed-training tests.

**Acceptance:** Same recorded inputs reproduce metrics within a documented numerical tolerance. All predictions reference immutable versions. Moving an MLflow alias does not change an existing assignment. Locked test labels stay out of iteration. Low-sample evaluation displays inconclusive rather than success.

**Evidence:** Two MLflow run exports, evaluation JSON/Markdown, comparison screenshots, reproducibility procedure. A candidate is allowed to lose to the baseline; an honest comparison is the deliverable.

## 6. M4 — Telemetry, query tuning, and recovery

**Work packages**

- QF-040: Add structured JSON logs and W3C trace context through API, outbox, Kafka, and worker processing.
- QF-041: Add metrics and dashboards for admission, backlog, lag, score latency/errors, job leases, labels, models, and host resources.
- QF-042: Add actionable alerts with thresholds, runbook links, and stale/absent telemetry handling.
- QF-043: Measure the declared performance workload; tune one real PostgreSQL query with before/after plans.
- QF-044: Implement logical backup and restore into a clean environment; verify counts, model manifests, and a prediction afterward.
- QF-045: Execute the resilience matrix and document remaining single-host risks.

**Acceptance:** A prediction can be followed across services from a receipt. A planned fault triggers the intended alert and recovery procedure. The restore is tested, not just the backup command. Performance reports include machine, duration, concurrency, offered/accepted/processed rates, failures, and resource consumption.

**Evidence:** Grafana dashboard exports, trace screenshot, fault-drill report, query tuning note, restore report, performance report.

**Stop rule:** Reduce retention/load or service scope if the full profile cannot maintain disk/memory headroom. Do not buy larger infrastructure before identifying the constraint.

## 7. M5 — Terraform, Ansible, and AWS cost discipline

**Work packages**

- QF-050: Bootstrap versioned/encrypted remote state with native S3 locking; isolate state from application and transient SSM buckets.
- QF-051: Provision VPC/subnet/routes, restricted security group, instance profile, encrypted volumes, ECR, artifacts, logs, alarms, budget notifications, and shutdown mechanism.
- QF-052: Implement Ansible roles for base packages, Docker, restricted directories, runtime secrets, Compose, backup timers, and health checks.
- QF-053: Configure Ansible SSM connectivity and transient object cleanup; prove second-run idempotence.
- QF-054: Deploy a tested image digest, migrate with a reviewed job, seed only synthetic demo data, and verify access through SSM.
- QF-055: Exercise stop/start, backup/restore, application rollback, cost reconciliation, and teardown inventory.

**Acceptance:** Fresh lab provisioning is documented from account prerequisites onward. Second Ansible run reports no unexpected changes. No public database/broker/UI listener is reachable. Paid LLM remains off. A stopped host accrues only documented retained-resource charges. No secret appears in state, user data, source, or logs.

**Evidence:** Redacted Terraform plan, Ansible idempotence recap, deployment manifest, IAM/network diagram, cost ledger, restore/teardown checklist.

**Stop rule:** Pause deployment if account access, prices, budget, or secret-handling assumptions cannot be verified. Continue local development rather than provisioning an unreviewed architecture.

## 8. M6 — Controlled rollout and incident investigation

**Work packages**

- QF-060: Implement immutable release generations, stable cohorts, approved transitions, warmed artifacts, and rollback semantics.
- QF-061: Bind approval to action content, scope, target, generation, expiry, and durable action ID; add stale/replayed/modified approval tests.
- QF-062: Build incident evidence collection and the bounded read/proposal tools; reuse SiliconOps patterns where suitable.
- QF-063: Add deterministic assistant fixtures and 30–50 scenario evaluations. Integrate an optional Bedrock adapter only after limits are tested.
- QF-064: Add atomic token-budget reservation, usage reconciliation, model allowlist, timeout limits, and cost reporting.
- QF-065: Implement UI for evidence, uncertainty, approval, action execution, and audit history.

**Acceptance:** A canary never changes because an alias changed. A prompt injection in a log cannot invoke an unauthorized action. A changed or expired proposal cannot execute. Concurrent requests cannot spend the same reserved token budget. An approved rollback restores routing for new events and preserves past assignments. Missing labels do not appear as a quality success.

**Evidence:** Scenario evaluation report, before/after release history, approval rejection cases, cost trace, incident walkthrough.

## 9. M7 — Demo, documentation, and release package

**Work packages**

- QF-070: Create safe seed/reset commands limited to the demo environment and named tenant; require an explicit local confirmation flag for destructive reset.
- QF-071: Prepare three workshop exercises: ingestion failure, model comparison, and approved rollback.
- QF-072: Rehearse a 5–7 minute demo from a clean state; test a no-paid-LLM path and a cloud-independent local fallback.
- QF-073: Publish architecture, decisions, operations, evaluation limitations, test reports, and actual cost evidence without secrets.
- QF-074: Create a tagged release, short video, screenshots, and narrowly accurate resume bullets based on measured outcomes.

**Acceptance:** Another person can follow the quickstart without undocumented manual fixes. The demo resets predictably, failure messages are understandable, broken/degraded states are visible, and every quantitative claim points to a report. AWS resources can be stopped/removed using the runbook.

## 10. Stretch backlog and scope control

| Extension | Additional effort | Add only when |
| --- | ---: | --- |
| gRPC inference service | 12–20 h | There is a measured need or a targeted API/distributed-systems role |
| Local kind and Helm | 16–24 h | Compose workflow, recovery, and core CI pass |
| LaunchDarkly assistant configuration | 8–12 h | Account/SDK access is verified; classical release authority stays in PostgreSQL |
| QuickSight reporting | 8–12 h | A real dashboard question exists and extra subscription/embedding costs are budgeted |
| FinOps report | 8–12 h | Actual tagged cost data exists; no speculative savings claims |

Do not add all extensions simultaneously. Pick one according to the next job target. Re-estimate if a project direction requires Databricks, computer vision, edge hardware, public multitenant hosting, or production SLAs: those are distinct workstreams.
