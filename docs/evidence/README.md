# Evidence

Everything below was measured on **2027-01-01** on one laptop. AWS results from the same day are in
[aws/README.md](aws/README.md) (provisioned, tested, destroyed).
Each line links to the machine-readable output of the command that produced it. Re-run the command to refresh it.

## Reference environment

| Item | Value |
| --- | --- |
| Host | Apple M5, macOS 27.2.1, Docker Desktop 29.8.0 (linux/aarch64) |
| Docker VM | 10 CPUs, 7.75 GiB memory (below the plan's 16 GiB full-profile target) |
| Python | 3.12.16 (`python:3.12.16-slim@sha256:df5f432e…`), lock file `requirements/lock.txt` |
| Key libraries | FastAPI 0.170.9, SQLAlchemy 2.1, psycopg 3.3.11, scikit-learn 1.10.0, numpy 2.6.0, pandas 3.1.2, confluent-kafka 2.16.2, MLflow 3.19.0, OpenTelemetry SDK 1.46.2 |
| Services | PostgreSQL 17.12, Kafka 4.3.2 (KRaft, 1 broker), MLflow 3.19.0, OTel Collector 0.167.0, Tempo 2.10.11, Prometheus 3.17.0, Grafana 13.4.1 |
| Web | React 19.3.1, Vite 8.4.6, TypeScript 7.1.2, TanStack Query 5.109.0, Playwright 1.66.1 |
| Image digests | See [m0-environment.md](m0-environment.md) |

## Test results

| Suite | Result | Report |
| --- | --- | --- |
| Unit: contracts, canonical hashing, cohorts, ML (split, leakage, fit scope, reproducibility, gates), assistant (38 scenarios), settings | 52 passed | `make test` → [test-reports/unit.xml](test-reports/unit.xml) |
| Integration: real PostgreSQL, non-owner roles, RLS, idempotency, leases, releases, approvals, assistant loop, budget, labels, replay | 57 passed | `make test-integration` → [test-reports/integration.xml](test-reports/integration.xml) |
| Streaming: real Kafka broker (F03, F04, F06, F08, F09, trace propagation, per-device partitioning) | 7 passed | `make test-streaming` → [test-reports/streaming.xml](test-reports/streaming.xml) |
| Web unit (Vitest) | 5 passed | `make test-web` |
| Browser journeys (Playwright, Chromium) | 4 passed: ingestion → processed, actionable validation failure, viewer denied, comparison shows gates/limitations | `make e2e` |
| Lint / types | ruff clean, ruff format clean, mypy: no issues in 53 files; `tsc --noEmit` clean | `make lint` |
| Terraform | `validate` passes for `bootstrap` and `demo` (offline, `-backend=false`); provider lock files committed | CI job `terraform` |
| Assistant scenarios | 38/38 with the deterministic provider; 0 denied tool calls; 0 citation problems | `make scenarios` |

## Fault drills against the running stack

`make test-resilience` → [fault-drills-latest.json](fault-drills-latest.json): **5/5 passed**, zero unaccounted accepted
events and zero duplicate prediction keys.

| Drill | Fault | Accepted | Processed | Outcome |
| --- | --- | ---: | ---: | --- |
| F02 | Restart API after commits | 20 | 20 | Receipts served after restart |
| F03 | Kill relay | 25 | 25 | No duplicates |
| F04 | Stop Kafka while accepting | 30 | 30 | 30 pending while down; drained after restart |
| F05/F06 | Kill scorer between batches | 80 | 80 | Redelivery idempotent |
| F07 | Stop PostgreSQL | 30 | 30 | API returned **503**, not 202, while the DB was down; recovered |

Limitation: the host drills kill containers at coarse points in time. The exact crash windows (republish after ack,
crash after DB commit before offset commit, DLQ unavailable) are covered deterministically by `tests/streaming`.
Not exercised yet: F13 (disk safety margin), F15 on AWS.

## Performance (smoke workload)

`make benchmark RATE=10 DURATION=300` → [benchmark-smoke-10eps.json](benchmark-smoke-10eps.json), Kafka delivery mode,
client and stack on the same Docker host, 20 concurrent client threads.

| Metric | Result | Plan target |
| --- | --- | --- |
| Offered / accepted / rejected | 3,000 / 3,000 / 0 | all receipts reconcile |
| Processed / intervention required / outstanding | 3,000 / 0 / 0 (drained 4.8 s after offering stopped) | — |
| API acceptance latency p50 / p95 / p99 | 9.3 / 14.9 / 17.8 ms | p95 < 250 ms at 20 clients |
| End-to-end (accepted → persisted prediction) p50 / p95 / p99 / max | 118 / 221 / 594 / 820 ms | p95 < 1 s |
| Peak container memory (5 min) | Kafka 852 MiB, API 175 MiB, scorer 152 MiB, PostgreSQL 131 MiB | within per-service ceilings |

Only the 10 events/s smoke workload has been measured. The 100 events/s × 30 min sustained run, the 100,000-event replay,
and saturation discovery have **not** been run.

## Other measurements

| What | Result | Evidence |
| --- | --- | --- |
| Logical backup + restore into a disposable database | PASS: all 6 table counts match, 4/4 artifact digests verified, a stored prediction re-scored to the identical value, restore + reconcile in 4.8 s | `make backup && make restore-check` → [restore-check-latest.json](restore-check-latest.json) |
| Query tuning (400k-event tenant, 1M rows total, app role + RLS) | 202.7 ms → 0.022 ms execution; 1,175,712 → 28 shared buffers; 96 KiB partial index; inserts 53.6 → 64.0 µs | [query-tuning-latest.json](query-tuning-latest.json), ADR-022, migration 0002 |
| Scripted demo walkthrough | canary → fault → detector incident in ~30 s → fixture investigation → stale approval rejected → rollback → recovery | [walkthrough-latest.json](walkthrough-latest.json) |
| Cross-service trace | One trace contains `POST /api/v1/events` (qf-api) and `score.kafka` (qf-scorer) | Tempo API, see [m0-environment.md](m0-environment.md) |
| Training reproducibility | Retraining after a reset reproduced PR-AUC, recall, and threshold exactly | [model report](../model-report.md) |
| MLflow memory | 1.5 GiB idle by default → 370 MiB with the job runner disabled | ADR-021 |

## Not done (by design or pending your decision)

- AWS: done once and torn down ([aws/README.md](aws/README.md)); the actual bill is not yet reconciled ([cost ledger](cost-ledger.md)).
- Locked test-split evaluation: implemented, **not run**, pending your review of the gates ([model report](../model-report.md)).
- Live Bedrock evaluation of the 38 scenarios: not run; paid calls are off.
- Screenshots: [docs/screenshots](../screenshots/README.md). Video, tagged release, resume bullets: not produced.
- Stretch items (gRPC, kind/Helm, LaunchDarkly, QuickSight, FinOps): not started.
