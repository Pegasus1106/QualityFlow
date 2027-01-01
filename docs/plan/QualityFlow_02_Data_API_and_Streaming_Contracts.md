# 02 — Data, API, and streaming contracts

## 1. Dataset and honest domain model

Use the [UCI AI4I 2020 Predictive Maintenance dataset](https://archive.ics.uci.edu/dataset/601/ai4i). It is a synthetic dataset with 10,000 instances. Preserve attribution and its published license in the repository. Record the original download URL, retrieval date, SHA-256 hash, parser version, and row count in a manifest.

Use an explicit feature allowlist:

| Field | Representation |
| --- | --- |
| Type | Categorical: L, M, or H |
| Air temperature [K] | Finite numeric value |
| Process temperature [K] | Finite numeric value |
| Rotational speed [rpm] | Finite numeric value |
| Torque [Nm] | Finite numeric value |
| Tool wear [min] | Finite numeric value |

The target is `Machine failure`. Exclude UDI/Product ID and failure-mode target columns such as TWF, HDF, PWF, OSF, and RNF from the model features. Reject unknown feature keys rather than passing an entire CSV row to the model. Labels travel through a separate path.

Generate device identifiers and timestamps for replay demonstrations, and label them as simulated. Source row order is not a measured timestamp; a generated device ID does not turn these records into a real longitudinal fleet. The project demonstrates classification and streaming operations, not validated advance failure forecasting.

### Splitting and leakage control

1. Preserve original source row identity internally for deduplication and split tracking, not as a predictor.
2. Create a reproducible blocked source-order split: first 60% train, next 20% validation, final 20% locked test. This is a conservative operational exercise for source-order dependence, not a claim of chronological field validation.
3. Inspect and report positive/negative counts in every split before training. If a split is too small for credible evaluation, report that limitation or revise the evaluation protocol before modeling. Do not search splits until a candidate wins.
4. Fit encoders, imputers, and scalers on train only. Select thresholds and model settings on validation only.
5. Keep test labels out of development dashboards. Evaluate the final selected model once under the recorded protocol. Repeatedly consulting test results requires treating that set as development data and obtaining a new evaluation basis.
6. A secondary stratified split may be reported as synthetic classification analysis, with its own manifest and limitations; never combine its metrics with the primary protocol.

## 2. Event contract

Illustrative JSON; exact field names become a versioned schema in M0:

```json
{
  "schema_version": 1,
  "event_id": "6f143d4a-7803-47b5-b069-cb030bd7f841",
  "device_id": "sim-device-0042",
  "observed_at": "2027-02-01T10:00:00Z",
  "dataset_version": "ai4i-manifest-v1",
  "features": {
    "type": "M",
    "air_temperature_k": 298.1,
    "process_temperature_k": 308.6,
    "rotational_speed_rpm": 1551,
    "torque_nm": 42.8,
    "tool_wear_min": 0
  }
}
```

The authenticated tenant is added by the server. The server also records `accepted_at`, canonical payload hash, original receipt ID, `processing_run_id`, release-policy generation, assigned immutable model version, and correlation/trace IDs. Do not accept those authoritative fields from a client.

Validate finite numbers, allowed categories, byte size, timestamp syntax and skew policy. Use broad engineering bounds for impossible input; publish the exact bounds and distinguish them from model training distribution warnings. A valid but out-of-distribution event should be visible, not silently rewritten.

Every replay fixture states whether its timestamps represent simulated event time or processing time. UI latency metrics use server acceptance and processing timestamps; they do not subtract unrelated simulated clocks.

## 3. API surface

Version all application routes under `/api/v1`. Use UUID identifiers, UTC timestamps, bounded pagination, typed errors, and a `request_id` in responses. Require authentication except health endpoints. Avoid claiming a 202 response means work has completed.

| Method and route | Behavior / permission |
| --- | --- |
| `POST /sessions` | Create short-lived session for a seeded demo user |
| `POST /datasets` | Engineer uploads bounded CSV; durable validation job and receipt |
| `GET /datasets/{id}` | Manifest, status, validation errors, split counts |
| `POST /events` | Durable single-event acceptance; return receipt |
| `GET /receipts/{id}` | Accepted, queued, processed, rejected, or intervention required |
| `POST /replays` | Bounded source manifest/window/rate; engineer permission |
| `POST /labels` | Validated delayed labels joined to authorized event IDs |
| `POST /training-runs` | Bounded algorithm/search config and split manifest |
| `GET /training-runs/{id}` | Job state, MLflow link, parameters, artifact reference |
| `GET /models` | Versions eligible for tenant-visible comparison |
| `GET /evaluations/{id}` | Counts, metrics, uncertainty, constraints, provenance |
| `POST /release-proposals` | Engineer proposes version-pinned policy change |
| `POST /approvals` | Admin approves exact action content and scope |
| `POST /actions/{id}/execute` | Admin executes valid approved action idempotently |
| `GET /release-policies/current` | Active generation and champion/candidate assignments |
| `GET /predictions` | Filtered/paginated results with model and run references |
| `GET /incidents/{id}` | Evidence, diagnosis, proposals, timeline |
| `POST /incidents/{id}/investigations` | Bounded assistant job, paid adapter off by default |
| `GET /audit-events` | Authorized timeline; redact sensitive content |
| `GET /health/live`, `/health/ready` | Process liveness / required dependency readiness |

Standard errors include `INVALID_INPUT`, `IDEMPOTENCY_CONFLICT`, `FORBIDDEN`, `BACKLOG_LIMIT`, `STALE_APPROVAL`, `MODEL_UNAVAILABLE`, and `DEPENDENCY_UNAVAILABLE`. Return actionable messages and `Retry-After` where appropriate. Keep health output free of credentials and topology secrets.

Use an `Idempotency-Key` for job/release creation in addition to event IDs. Persist key, canonical request hash, response pointer, tenant, actor, and expiry. A repeated key with different content is 409. Do not implement idempotency as an in-memory dictionary.

## 4. Core relational schema

| Table/group | Important keys, constraints, and queries |
| --- | --- |
| `tenants`, `users`, `memberships` | Trusted membership/role lookup; no client-selected privilege |
| `datasets`, `dataset_versions`, `split_manifests` | Immutable content hashes and split membership; versioned parse report |
| `ingest_events` | Unique `(tenant_id, event_id)`; immutable payload hash and initial assignment |
| `outbox` | Unique logical message ID; indexed unpublished status/created time |
| `jobs` | Status, lease owner/expiry, monotonically increasing lease generation, attempts, heartbeat, idempotency key |
| `processing_runs`, `processing_assignments` | Source window and fixed version per event; distinguish canonical processing and backfills |
| `model_versions`, `evaluations` | Application references to immutable MLflow version, artifact digest, dataset/code manifest |
| `predictions` | Unique `(tenant_id, processing_run_id, event_id, model_version)`; score, threshold, timings |
| `labels` | Authorized event ID, label source/version, availability time; corrections explicitly versioned |
| `release_policies` | Tenant, monotonically increasing generation, immutable policy snapshot |
| `action_proposals`, `approvals`, `actions` | Canonical content digest, actor, expiry, expected generation, durable execution state |
| `incidents`, `audit_events` | Evidence pointers and append-only application history |

Add foreign keys and check constraints, not only application checks. Use indexes driven by actual queries: tenant/time pagination, device history, pending outbox age, active leases, and model evaluation lookup. Avoid indexing every JSON field. In M4, use `EXPLAIN (ANALYZE, BUFFERS)` on a disposable seeded database and report before/after plans, latency, index size, and write overhead. `ANALYZE` executes the query, so never casually run it against destructive statements.

Application audit history is append-only through its database role and protected backups. It is not tamper-proof against a database superuser; document this boundary.

Acquire jobs with a short transaction using `FOR UPDATE SKIP LOCKED`, then release the transaction before long-running work. Increment a lease generation on each acquisition. A heartbeat or completion must compare both owner and generation, so an expired worker cannot publish success after another worker has taken over. Write attempt artifacts to distinct immutable keys; only the current lease holder can finalize the authoritative job/model reference. Apply the same ownership/timeout discipline to concurrent outbox relays, while retaining consumer idempotency because publishing and marking cannot be one database/broker transaction.

## 5. Durable ingestion and delivery semantics

```mermaid
sequenceDiagram
    participant C as Client
    participant A as API
    participant D as PostgreSQL
    participant R as Relay
    participant K as Kafka
    C->>A: Submit event
    A->>D: Transaction: event, assignment, outbox
    D-->>A: Commit
    A-->>C: 202 with receipt
    R->>D: Read pending outbox
    R->>K: Publish message
    K-->>R: Acknowledge
    R->>D: Mark published
```

The API must read a consistent release snapshot when creating the assignment. Policy updates and acceptance must use a defined transaction/locking scheme so every accepted event has a real committed generation and exact version.

Include an internal envelope containing the server-derived tenant, canonical event reference/hash, processing run, assignment reference, and schema version. Workers verify these against committed records rather than trusting a client-supplied model or tenant field. Restrict Kafka producer access to the API relay and explicitly authorized test utilities; keep the broker internal to the lab. A mismatched envelope is quarantined and investigated, not scored under a different tenant.

### Kafka configuration

- Topic `qualityflow.readings.v1`: three partitions, key by `(tenant_id, device_id)` for per-device partition ordering. Replication factor 1 and minimum in-sync replicas 1 in the lab.
- Producer: acknowledgements from all available in-sync replicas, idempotence enabled, bounded retry/backoff. With one replica this does not provide multi-broker durability.
- Consumer group `qualityflow.scorers.v1`: manual offset commits; commit only contiguous completed offsets after successful database persistence. Begin with sequential handling per partition to simplify correctness.
- Topic `qualityflow.readings.dlq.v1`: original event reference, schema version, typed failure, attempt metadata, correlation ID; avoid copying sensitive raw payloads unnecessarily.
- Optional `qualityflow.predictions.v1`: publish through a database outbox if downstream use is demonstrated; do not add an unreliable dual write.
- Bound retention by both time and bytes. Initial targets: 24 hours/1 GiB per raw-topic partition, smaller DLQ allocation, with headroom verified against total disk and all replicas/segments. Retention is not a backup.

### Crash and duplicate behavior

The relay can crash after Kafka accepted a record but before the outbox is marked published. The record will be sent again. The scoring worker can crash after committing a prediction but before committing its offset. It will receive the event again. Both cases must converge to the same stored prediction through unique constraints and fixed assignments.

The system promises **at-least-once delivery with idempotent stored effects for the defined prediction key**, not universal end-to-end exactly-once delivery. Any external action needs its own durable idempotency contract.

For a transient database failure, pause processing and retry without advancing offsets; keep polling appropriately to maintain consumer membership. For a deterministic poison record, write and acknowledge the DLQ record before advancing its source offset. If the DLQ is unavailable, retain/retry the source record and surface the blockage.

## 6. Reprocessing, labels, and backpressure

Canonical ingestion preserves `(tenant_id, event_id)`. Same ID and same hash returns the original receipt; same ID and changed content returns 409. Backfills create a new `processing_run_id` with an explicit dataset/window, approved event limit, pinned model version, and purpose. They do not manufacture new source identities or overwrite old predictions.

Labels arrive independently through a versioned, authorized association with event IDs. Label availability time controls which online quality metrics are valid. Show unmatched labels, missing labels, and label delay. No outcome label belongs in the scoring envelope.

Initial capacity policies to validate in load tests:

- Dataset upload limit: 20 MiB; streaming event limit: 16 KiB; replay limit: 100,000 events per approved run.
- One active training job and one active replay per tenant in the demo; bounded global concurrency.
- Outbox warning at 1,000 pending records or oldest age above 60 seconds; stop new event acceptance at 10,000 pending records or a database/disk safety threshold, whichever occurs first.
- Return 429 for a tenant quota and 503 for unavailable durability/system saturation. Never return 202 for discarded input.

These are starting settings, not demonstrated throughput guarantees. Store them as reviewed configuration, expose the reason for rejection, and revise them from measured memory/disk/latency evidence.
