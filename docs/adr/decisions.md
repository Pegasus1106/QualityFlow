# Architecture decision record

Status values: **Implemented** (code + test evidence in this repository), **Written** (code exists but has not run in its
target environment), **Deferred**.

| ADR | Decision | Status | Where / evidence |
| --- | --- | --- | --- |
| 001 | Local-first vertical slice, then streaming | Implemented | `delivery_mode=direct` (core profile) and `kafka` share `qf_worker.scoring.process_envelope` |
| 002 | PostgreSQL is the application system of record | Implemented | `db/migrations/versions/0001_initial_schema.py` |
| 003 | Transactional outbox + at-least-once Kafka with idempotent effects | Implemented | `qf_core.ingest`, `qf_worker.relay`, `qf_worker.scorer`; `tests/streaming`, fault drills |
| 004 | Immutable model versions pinned in assignments | Implemented | `processing_assignments`; `test_alias_resolves_once_and_moving_it_does_not_change_assignments` |
| 005 | MLflow separate DB/user, operator-only | Implemented | `db/init/00-roles.sh`, `compose.mlflow.yaml` |
| 006 | CPU tabular models on public synthetic data | Implemented | `qf_ml`; [model report](../model-report.md) |
| 007 | One-host AWS lab, not managed HA services | Implemented (one session) | `infra/terraform/demo`; [AWS session evidence](../evidence/aws/README.md) |
| 008 | Terraform for infrastructure, Ansible for host configuration | Implemented (one session) | `infra/terraform`, `infra/ansible` |
| 009 | Bounded assistant separate from the action executor | Implemented | `qf_agent.tools`, `qf_core.releases.execute_action`; 38 scenarios |
| 010 | PostgreSQL owns classical model release policy | Implemented | `release_heads` CAS; MLflow aliases never route |
| 011 | Optional LaunchDarkly only for assistant config | Deferred | Stretch item; not started |
| 012 | No default vector DB, Redis, Temporal, GPU, or EKS | Implemented | None present |
| 013 | Polling before SSE/WebSockets | Implemented | TanStack Query `refetchInterval` |
| 014 | No public inbound access | Implemented locally / Written for AWS | All Compose ports bind 127.0.0.1; SG has no ingress rules |
| 015 | Paid LLM disabled in CI and by default | Implemented | `QF_PAID_LLM_ENABLED=false`; `BedrockProvider` refuses to construct |

## Decisions made during implementation

### ADR-016: One shared scoring function for both delivery modes
- **Context.** M1 requires a working slice without Kafka; M2 adds Kafka. Two scorers would drift.
- **Decision.** `process_envelope` is the only scoring path. The direct dispatcher and the Kafka consumer differ only in
  how they obtain envelopes and acknowledge them.
- **Consequence.** Idempotency, quarantine, and fault behavior are tested once and apply to both paths.

### ADR-017: Raw SQL through SQLAlchemy Core instead of an ORM
- **Context.** RLS policies, partial indexes, `FOR UPDATE SKIP LOCKED`, and `EXPLAIN` tuning are central.
- **Decision.** Hand-written migrations and parameterized `text()` queries.
- **Alternatives.** SQLAlchemy ORM models + autogenerate. Rejected: would duplicate the schema and hide lock clauses.
- **Consequence.** No model/migration drift; queries are visible for review. Colons in SQL literals must be escaped (`\:`).

### ADR-018: Jobs worker lanes
- **Context.** A 100,000-event replay runs for minutes; investigations must not wait behind it, and training concurrency
  must stay at one.
- **Decision.** Three lanes in one process, each leasing only its job kinds. A partial unique index enforces one active
  train/replay/backfill per tenant.

### ADR-019: Seed-time bootstrap of the first trained champion
- **Context.** A fresh tenant has only the fixture model. The first promotion to a trained baseline is a bootstrap step.
- **Decision.** `demo.seed` writes generation 1 directly and records `seed.baseline_champion` in the audit log, clearly
  marked as not an approved action. All later changes go through proposals and approvals.

### ADR-020: API runs one process per container
- **Context.** `prometheus_client` metrics are per process; with two uvicorn workers, each scrape saw half the counters.
- **Decision.** One uvicorn process. Scale by replicas, not in-process workers.

### ADR-021: MLflow job runner disabled
- **Context.** MLflow 3.19 starts a GenAI job runner with eight Huey consumers (~220 MB each). Measured idle memory was
  ~1.5 GiB, over the plan's 1 GiB budget.
- **Decision.** `MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false` and `--workers 1`. Measured idle memory afterwards: 370 MiB.

### ADR-022: Rewritten intervention-list query + partial index
- **Context.** Listing failed receipts sorted by `ingest_events.accepted_at` scanned 1.1 M buffers on a 400k-event tenant.
- **Decision.** Sort by `processing_assignments.created_at` (written in the same acceptance transaction) and add a partial
  index on failed assignments. See [query tuning evidence](../evidence/query-tuning-latest.json).
- **Consequence.** 202.7 ms → 0.022 ms execution; 96 KiB index; insert cost 53.6 → 64.0 µs per event+assignment.
  The index alone did not change the original query's plan.
