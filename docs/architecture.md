# Architecture

```mermaid
flowchart TD
    U[React UI] --> A[FastAPI /api/v1]
    A -->|one transaction: event + assignment + outbox| D[(PostgreSQL: RLS, app system of record)]
    D --> R[Outbox relay]
    R -->|direct mode| S[Scoring function]
    R -->|kafka mode: acks=all, idempotent producer| K[Kafka qualityflow.readings.v1, 3 partitions]
    K --> C[Scoring consumer: manual contiguous commits]
    C --> S
    S -->|idempotent insert| D
    C -->|poison / quarantined| Q[Kafka DLQ + dlq_records]
    J[Jobs worker: leased lanes] --> D
    J --> M[MLflow: separate DB/user, operator-only]
    J --> F[(Artifacts: local volume or S3, immutable keys)]
    J --> I[Detector: opens incidents]
    A --> X[Action executor: CAS on release head]
    J --> G[Assistant: read-only tools + draft proposals]
    G -.draft only.-> D
```

## Components

| Component | Process | Durable state and failure behavior |
| --- | --- | --- |
| API | `uvicorn qf_api.app:app` (1 process) | Returns 202 only after the acceptance transaction commits. 503 when PostgreSQL is unavailable. |
| Relay | `python -m qf_worker.relay` | Leases outbox rows (`FOR UPDATE SKIP LOCKED`, 30 s lease). `direct`: scores in-process. `kafka`: publishes, waits for broker ack, then marks. May republish after a crash. |
| Scorer | `python -m qf_worker.scorer` | Group `qualityflow.scorers.v1`. Sequential per message; synchronous offset commit after DB effects. Pauses partitions and retries on DB/DLQ failure without advancing offsets. |
| Jobs worker | `python -m qf_worker.jobs_worker` | Three lanes so a long replay never blocks investigations: `ml` (train, final_evaluate, dataset_validate), `stream` (replay, backfill), `assist` (investigate). Fenced leases; detector every 15 s. |
| MLflow | `mlflow server` (1 worker, job runner disabled) | Separate `mlflow` database and role. Aliases resolved to immutable versions before routing. |
| Telemetry | OTel Collector → Tempo; Prometheus; Grafana | Off the correctness path. Trace context crosses Kafka via the `traceparent` header. |

## Tenant boundary

- Every tenant-owned table carries `tenant_id` and has `ENABLE` + `FORCE ROW LEVEL SECURITY` with a policy comparing it to
  `current_setting('app.tenant_id')`.
- The API connects as `qf_app` (NOSUPERUSER, NOBYPASSRLS). Each unit of work runs in a transaction that sets the tenant with
  `set_config(..., true)` (equivalent to `SET LOCAL`), so pooled connections never carry a tenant forward
  (`test_pooled_connection_does_not_leak_tenant_context`).
- Workers connect as `qf_worker`, which has the same tenant policies plus unrestricted access to the system queues
  (`jobs`, `outbox`, `dlq_records`) so they can lease work. Before scoring, a worker verifies the Kafka envelope against the
  committed assignment under the envelope's tenant; a mismatch is quarantined.
- Tenant membership and role are read from `memberships` on every request. The JWT carries only user ID and selected tenant.
- `audit_events` is INSERT/SELECT only for application roles. A database superuser can still alter it; backups are the
  protection against that.

## Delivery semantics

At-least-once delivery with idempotent stored effects for the prediction key
`(tenant_id, processing_run_id, event_id, model_version_id)`.

| Crash window | What happens | Test |
| --- | --- | --- |
| API dies before commit | No receipt exists; client retry is accepted once | `test_concurrent_identical_submissions_converge`, drill F02 |
| Response lost after commit | Same event ID + same content returns the original receipt; changed content is 409 | `test_same_id_*` |
| Relay dies after broker ack, before marking | Record republished after lease expiry; scorer returns `duplicate` | `test_f03_*`, drill F03 |
| Kafka down | Events stay in the outbox (visible backlog); admission stops at 10,000 pending with 503 | `test_f04_*`, `test_backlog_limit_rejects_visibly`, drill F04 |
| Scorer dies after DB commit, before offset commit | Redelivered; insert is a no-op | `test_f06_*`, drill F05/F06 |
| PostgreSQL down during scoring | Offsets held, partitions paused, retry with backoff and jitter; API returns 503 | drill F07 |
| Malformed record | DLQ record acknowledged first, then offset committed | `test_f08_*` |
| DLQ unavailable | Source offset does not move | `test_f09_*` |

## Release control

The database is the only routing authority. `release_heads` holds one row per tenant. Event acceptance reads it
`FOR SHARE`; the executor takes `FOR UPDATE`, compares the generation with the approval's `expected_generation`, and writes
a new immutable `release_policies` generation in the same transaction as the `actions` row and the audit record.

Cohorts come from `sha256(tenant | device | "cand:<candidate id>")` mod 10,000, so a canary that grows from 10% to 25%
keeps its original devices. Each assignment pins the model version and generation at acceptance; retries, alias moves,
and later rollbacks do not change it. Rescoring old events requires a separate approved backfill that creates a new
processing run.

## Assistant

The assistant sees nine tools (seven read, two draft-proposal). It has no shell, SQL, filesystem, URL fetch, restart,
approve, or execute tool. A proposal it drafts has status `draft`; an engineer must submit it and an admin must approve
the exact content digest before the executor will act. The default provider is a deterministic rules engine badged
`FIXTURE` in the UI. The Bedrock adapter reserves a worst-case cost atomically before each call and is disabled unless
`QF_PAID_LLM_ENABLED=true`, a model ID, and verified token prices are all configured.
