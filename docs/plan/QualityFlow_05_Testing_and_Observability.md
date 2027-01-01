# 05 — Testing, observability, and reliability strategy

## 1. Test the contracts that could break the demo

Use fast unit tests for deterministic logic, real-container integration tests for persistence/delivery semantics, and a small set of browser journeys for user outcomes. Do not use mock-only tests to claim Kafka, RLS, or transaction correctness. Coverage percentages are diagnostic; passing a meaningful failure scenario is more valuable than maximizing a number.

| Layer | Priority cases | Execution |
| --- | --- | --- |
| Unit / property | Schema bounds, feature allowlist, canonical hashes, cohorts, threshold logic, policy transitions, budgets | Every PR; deterministic, no network |
| Database | Migrations, constraints, leases, concurrent idempotency, RLS, pooled tenant context | Every PR against ephemeral PostgreSQL |
| Streaming | Outbox, duplicate delivery, offsets, poison messages, DLQ, replay | Integration CI against actual Kafka and PostgreSQL |
| ML | Split disjointness, preprocessing fit scope, label exclusion, fixed seeds, artifact integrity, insufficient samples | PR subset; complete suite on main/release |
| API | OpenAPI/schema compatibility, auth roles, tenant scope, pagination, errors, timeouts | Every PR |
| Browser | Upload to prediction, compare, approval/rollback, denied role, missing data, failed requests | Every PR smoke; full journeys on main |
| Resilience | Crash windows, dependency outage, storage pressure, restart, restore | Explicit fault suite/nightly where practical |
| Performance | Smoke, sustained replay, saturation discovery, query plans | Release/manual on declared hardware |
| Live AI/cloud | Paid provider integration, IAM, SSM access, image deployment | Explicit operator-triggered run only |

## 2. Critical invariant tests

1. **Durability:** No 202 is returned before the acceptance transaction commits. A PostgreSQL outage yields failure, not a successful receipt.
2. **Idempotency:** Concurrent identical submissions converge to one canonical event/receipt. Different content under the same event ID yields 409.
3. **Fixed routing:** Retried processing preserves model version, processing run, and cohort despite policy/alias changes.
4. **Stored effects:** Crash/retry does not create duplicate rows for the prediction unique key.
5. **Offset safety:** Only contiguous completed offsets advance; database/DLQ failure cannot skip unresolved records.
6. **Tenant isolation:** Requests cannot read or act on other tenants through IDs, labels, artifacts, jobs, traces, or tools. Test direct database access under the application role and connection reuse.
7. **Approval integrity:** Modified scope/version, stale generation, expired approval, wrong actor, and replayed action are rejected or return the existing idempotent result.
8. **Leakage control:** Labels and failure-mode columns never enter scoring features; preprocessing fits only train data; split membership is disjoint.
9. **Budget concurrency:** Parallel requests reserve funds atomically; retries and unknown usage cannot bypass the limit.
10. **Honest status:** Missing telemetry, delayed labels, failed gates, and unknown action outcomes cannot appear as success.

Include a lease-fencing race: worker A stalls, its lease expires, worker B acquires a newer generation, then A returns. A must fail its completion check and cannot overwrite B's result or publish an authoritative model version. Also test that a Kafka envelope with an altered tenant/hash is quarantined without cross-tenant access.

## 3. Fault-drill matrix

Inject faults only into named local/demo environments. Seed a known count of valid events and retain a reconciliation ledger of accepted, processed, DLQ, outstanding, and rejected records. A recoverable-fault pass requires explaining every accepted event, not merely seeing the service become green.

| ID | Fault | Required result |
| --- | --- | --- |
| F01 | Kill API before acceptance commit | No durable receipt; retry can accept once |
| F02 | Lose API response after commit | Same-ID retry returns original receipt |
| F03 | Kill relay after publish acknowledgement, before marking outbox | Republish is tolerated; stored prediction remains unique |
| F04 | Stop Kafka while accepting events | Outbox grows visibly; configured limit rejects new work; recover and drain |
| F05 | Kill scorer before result commit | Event is retried and persisted after restart |
| F06 | Kill scorer after result commit, before offset commit | Reprocessing is idempotent |
| F07 | Stop PostgreSQL during scoring | No offset advancement; controlled pause/retry and recovery |
| F08 | Send malformed raw Kafka fixture | Typed DLQ record; source offset advances only after DLQ acknowledgement |
| F09 | Make DLQ unavailable for poison event | Source remains pending; alert and no silent skip |
| F10 | Move registry alias during replay | Existing assignments still use pinned immutable version |
| F11 | Remove or corrupt candidate artifact | Failed verification; no activation; champion remains available |
| F12 | Change policy generation after approval | Stale action rejected; no unintended release change |
| F13 | Exhaust disk safety margin in bounded test volume | Alert/admission control before uncontrolled growth; no destructive host fill |
| F14 | Kill training worker / expire lease | Job recovers or terminates visibly without duplicate published model |
| F15 | Restore into clean database/volumes | Manifests/counts reconcile; known prediction and policy/audit references work |

Target zero unaccounted accepted events and zero duplicate stored prediction keys in these recoverable drills. Disk destruction, loss of the only broker volume, host loss between backups, and unavailable backups are explicit exclusions from that target. Document what must be replayed from source and what may be unrecoverable.

## 4. Performance plan

All values below are **provisional targets to validate**, not existing results or production SLAs.

| Workload | Initial target |
| --- | --- |
| Smoke | 10 events/second for 5 minutes; all receipts reconcile |
| Healthy sustained | 100 events/second for 30 minutes with declared event size and workload mix |
| End-to-end latency | p95 below 1 second from server acceptance to persisted prediction in healthy steady state; exclude simulated event age and label delay |
| API acceptance | p95 below 250 ms at 20 concurrent clients on the recorded reference host |
| Replay | 100,000 events with complete accounting; preserve assignments and no silent drops |
| Restore | Provisional recovery objective under 30 minutes for the small seeded lab; measure full restore and warmup |
| Backup freshness | Provisional RPO of 24 hours for backed-up database/artifacts; only valid while scheduled backups actually run |

The 30-minute 100 events/second test contains 180,000 events; it is separate from the bounded 100,000-event replay job and may submit multiple approved windows. Use held-out rows repeatedly only as transport fixtures with unique event IDs and explicit provenance; repeated rows do not create new independent ML evidence.

Start with warmup and a low-rate baseline. Increase offered load stepwise, for example 10 → 50 → 100 events/second, and explore higher rates only to locate saturation. Measure offered, accepted, rejected, processed, outstanding, and DLQ counts separately. Do not improve latency by excluding queued events or counting rejected requests as successful processing.

Record CPU credits/throttling on T3a, memory, disk I/O/free space, database locks/connections, Kafka lag, training concurrency, container versions, and image digests. Run baseline and optimized comparisons on the same configuration. Include cold artifact load and recovery measurements separately from warm steady state.

For query tuning, seed representative row counts and tenant distributions. Compare plans and timings for actual dashboard queries before/after an index or query change. Include index footprint and write impact; do not label an index useful only because it exists.

## 5. Metrics, traces, logs, and dashboards

| Dashboard | Key measurements | Suggested initial alert |
| --- | --- | --- |
| Ingestion | Accepted/rejected count, API latency, pending outbox and oldest age | Oldest pending >60 s for 2 min; warnings at 1,000 pending |
| Streaming | Consumer lag/age, processing rate, retries, DLQ | Lag grows for 5 min or no progress while backlog exists |
| Scoring | End-to-end histogram, model load, errors, version/cohort totals | >1% scoring errors over 5 min with a minimum event count |
| ML/data | Invalid features, distribution shifts, label coverage/delay, labeled metrics | Schema rejection spike; quality verdict disabled if labels insufficient |
| Jobs/releases | Lease age, failed jobs, stuck actions, policy generation | Expired lease not recovered; action exceeds execution timeout |
| Host | Memory, CPU/credits, disk/IO, service restarts, backup age | <20% free disk warning; critical/admission stop at a reviewed safety threshold |
| Assistant | Calls, tool denials, tokens, budget reserved/spent, latency | Budget nearing limit; unauthorized tool/action attempt |

Alert thresholds need minimum volume and missing-data behavior. A quiet simulator should not generate a false production incident, while an exporter disappearing during an active run must not look healthy. Use a demo-active signal to distinguish intentional shutdown from an unexplained loss of telemetry.

Propagate W3C trace context through Kafka headers. Create consumer spans linked to producer context and include database/job spans where useful. Store event IDs in structured logs/traces, not in Prometheus label dimensions. Metrics labels should be bounded values such as service, outcome, environment, and a small model/version set; uncontrolled tenant/device/event cardinality can exhaust memory.

Default retention: structured container logs rotated by size, Prometheus/Tempo about 24 hours, Kafka as specified in the streaming plan, CloudWatch exported logs 7 days. Export only operational logs needed for the cloud demo, not duplicate every trace into a paid service. Verify actual disk growth and adjust retention before a soak test.

## 6. CI and release gates

### Pull request

Run formatting, lint, types, unit/contract tests, ephemeral PostgreSQL tests, Kafka integration tests, frontend build, and the browser smoke suite. Paid LLM and AWS apply are disabled. Keep untrusted-fork workflows free of cloud credentials and privileged actions.

### Main branch

Run the full integration/browser suite; build images, generate an SBOM, scan images/dependencies, and publish immutable image digests. Scan failures block delivery according to a documented severity policy; exceptions require a reason, owner, and expiry. Scanning is not proof that software is vulnerability-free.

### Deployment

Use GitHub OIDC with a narrowly scoped AWS role and an explicitly selected deployment environment. A PR may validate Terraform and produce a plan; application of that plan is a separate operator-controlled action. Record commit, image digest, migration version, configuration version, and test report in a release manifest.

Use expand/contract database migrations. Prove old/new application compatibility before changing the schema. Application rollback should select the prior tested image and compatible policy; do not assume a destructive database down-migration is safe. Keep migration failures separate from serving activation.

### Release evidence

Publish machine-readable test summaries and a short human-readable report under `docs/evidence/`. State skipped tests and environmental limits. A small honest report that reproduces a failure is better evidence than an unqualified badge.
