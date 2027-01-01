# QualityFlow

**A full-stack ML platform for simulated manufacturing-quality operations: durable streaming ingestion, versioned
predictions, evidence-based model comparison, approval-bound releases, and a bounded incident-investigation assistant.**

QualityFlow follows one complete operational loop:

> ingest → predict → inspect → compare → approve → release → detect a regression → investigate → approve rollback → recover

All machine data, devices, tenants, and incidents are simulated (UCI AI4I 2020, a synthetic dataset). This is a
portfolio and learning system. It does not control equipment and is not a highly available production service.

![Model comparison](docs/screenshots/07-models-comparison.png)

---

## Contents

- [Highlights](#highlights)
- [Architecture](#architecture)
- [Technology](#technology)
- [Getting started](#getting-started)
- [Demo walkthrough](#demo-walkthrough)
- [Testing](#testing)
- [Measured results](#measured-results)
- [AWS deployment](#aws-deployment)
- [Repository layout](#repository-layout)
- [Security](#security)
- [Limitations](#limitations)
- [Documentation](#documentation)

## Highlights

- **Durable, idempotent ingestion.** The API returns `202` only after one PostgreSQL transaction commits the event, its
  pinned model assignment, and an outbox record. A repeated event ID with the same content returns the original
  receipt; changed content returns `409`.
- **At-least-once streaming with idempotent effects.** A transactional outbox feeds Kafka; the scorer commits offsets
  contiguously after database writes; poison records go to a dead-letter topic before their offset moves. Crash
  windows are covered by tests against a real broker.
- **Tenant isolation in the database.** Every tenant table uses PostgreSQL row-level security (`FORCE`d) under a
  non-owner role, with transaction-local tenant context that cannot leak through pooled connections.
- **Honest model evaluation.** Blocked source-order split, train-only preprocessing, validation-only selection,
  block-bootstrap confidence intervals, segment warnings, calibration, and provisional promotion gates that report
  `inconclusive` rather than success when the data cannot support a verdict.
- **Approval-bound releases.** Proposals are hashed; an admin approves the exact digest; the executor checks role,
  tenant, expiry, artifact integrity, and the expected policy generation (compare-and-swap). Canary cohorts are stable,
  and rollbacks never rewrite past assignments.
- **Bounded assistant.** Seven read-only tools plus two draft-proposal tools; no shell, SQL, or execute capability.
  It cites evidence IDs, reports missing evidence, and flags prompt-injection text. 38 scenario tests cover it. Paid
  LLM calls are off by default, with atomic budget reservation when enabled.
- **Operable.** OpenTelemetry traces across HTTP and Kafka, Prometheus alerts, a Grafana dashboard, fault drills,
  logical backup with a verified restore, Terraform and Ansible for a single-host AWS lab.

## Architecture

```mermaid
flowchart LR
    UI[React UI] --> API[FastAPI /api/v1]
    API -->|event + assignment + outbox<br/>one transaction| PG[(PostgreSQL<br/>row-level security)]
    PG --> RELAY[Outbox relay]
    RELAY --> KAFKA[Kafka]
    KAFKA --> SCORER[Scoring consumer]
    SCORER -->|idempotent insert| PG
    SCORER -.poison.-> DLQ[Dead-letter topic]
    JOBS[Jobs worker<br/>train · replay · backfill · investigate] --> PG
    JOBS --> MLF[MLflow<br/>operator-only]
    JOBS --> ART[(Artifacts<br/>local or S3)]
    API --> EXEC[Action executor<br/>CAS on policy generation]
```

Details: [docs/architecture.md](docs/architecture.md) · decisions: [docs/adr/decisions.md](docs/adr/decisions.md)

## Technology

| Layer | Stack |
| --- | --- |
| Frontend | React 19, TypeScript, Vite, TanStack Query; Vitest, Playwright |
| API and workers | Python 3.12, FastAPI, Pydantic, SQLAlchemy Core, psycopg 3, Alembic |
| Data and streaming | PostgreSQL 17, Apache Kafka 4.3 (KRaft), confluent-kafka |
| ML | scikit-learn, pandas, NumPy, MLflow |
| Observability | OpenTelemetry, Collector, Tempo, Prometheus, Grafana |
| Infrastructure | Docker Compose, Terraform, Ansible (over AWS Systems Manager), GitHub Actions |
| Optional AI | Amazon Bedrock Converse adapter (disabled by default) |

Exact versions are pinned in `requirements/lock.txt`, `apps/web/package-lock.json`, Terraform lock files, and
`infra/ansible/requirements.yml`.

## Getting started

### Prerequisites

- Docker Desktop (or Docker Engine) with Compose v2. 8 GiB of Docker memory runs core + streaming + MLflow; about
  16 GiB is recommended for the full profile with telemetry.
- GNU make and OpenSSL.
- Node.js 24 (optional; only for the web dev server and Playwright).

### Run locally

```bash
make env              # create .env with freshly generated secrets (git-ignored, mode 600)
make bootstrap        # build images from lock files; install web dependencies
make dev-core         # PostgreSQL, migrations, API, jobs worker, dispatcher, web UI
make seed-demo        # download AI4I (SHA-256 verified), seed demo tenants, train baseline and candidate
make demo-smoke       # one end-to-end, non-destructive check
```

Open <http://127.0.0.1:5173> and sign in as `admin`, `engineer`, or `viewer`. The demo password is the
`QF_DEMO_PASSWORD` value in your `.env`.

Additional profiles:

```bash
make dev-streaming    # + Kafka, Kafka relay, scoring consumer
make dev-full         # + MLflow, OpenTelemetry Collector, Tempo, Prometheus, Grafana
make stop             # stop containers; data volumes are kept
```

If a port is in use, set `QF_WEB_PORT`, `QF_GRAFANA_PORT`, `QF_PROMETHEUS_PORT`, or `QF_MLFLOW_PORT` in `.env`.
Run `make env` before the first `make dev-*`: the database volume keeps whichever passwords it was created with.

## Demo walkthrough

A scripted rehearsal runs the full loop through the public API in about 30 seconds:

```bash
docker run --rm -u root -v "$PWD":/app -w /app --network qualityflow_default --env-file .env \
  -e QF_API_URL=http://api:8000 qualityflow/python:dev python -m demo.walkthrough
```

It proposes and approves a 10% canary, shows a competing approval rejected as stale, injects a labeled demo fault,
waits for the detector to open an incident, runs the assistant, then submits, approves, and executes its rollback
draft. The presenter script and three workshops are in
[docs/runbooks/demo-and-workshops.md](docs/runbooks/demo-and-workshops.md).

| Incident investigation | Release history and approvals |
| --- | --- |
| ![Incident](docs/screenshots/09-incident-investigation.png) | ![Releases](docs/screenshots/08-releases.png) |

All screenshots: [docs/screenshots](docs/screenshots/README.md)

## Testing

| Command | Scope |
| --- | --- |
| `make test` | Unit, contract, ML, and assistant-scenario tests; web unit tests |
| `make test-integration` | API and database tests against real PostgreSQL with row-level security |
| `make test-streaming` | Delivery semantics against a real Kafka broker |
| `make test-resilience` | Fault drills against the running stack (restarts and kills containers) |
| `make e2e` | Playwright browser journeys |
| `make lint` | Ruff, formatting, mypy |
| `make benchmark` | Measured ingestion workload (manual, not part of CI) |
| `make backup` / `make restore-check` | Logical backup; restore into a disposable database and reconcile |

CI (`.github/workflows/ci.yml`) runs lint, types, unit, integration, streaming, web, end-to-end, Terraform validation,
and Ansible syntax checks, and on `main` builds images with an SBOM and a vulnerability scan. CI has no cloud
credentials and never makes paid LLM calls.

## Measured results

Measured 2027-01-01. Each value links to a report generated by a command in this repository.

| Area | Result |
| --- | --- |
| Automated tests | 52 unit · 57 integration · 7 Kafka · 5 web unit · 4 browser journeys; all passing |
| Fault drills (local and AWS) | 5/5: API restart, relay kill, Kafka stop, scorer kill, PostgreSQL stop; zero lost or duplicate predictions; `503` (never `202`) while the database was down |
| Ingestion at 10 events/s | API acceptance p95 14.9 ms; end-to-end p95 221 ms locally, 242 ms on AWS |
| Model comparison (validation) | Gradient boosting PR-AUC 0.717 (95% CI 0.574–0.815) vs. logistic-regression baseline 0.402 (0.277–0.542); exactly reproducible |
| Backup and restore | All table counts and artifact digests reconciled; a stored prediction re-scored identically |
| Query tuning | Intervention list on a 400k-event tenant: 202.7 ms → 0.022 ms |

Reports: [docs/evidence](docs/evidence/README.md) · model details: [docs/model-report.md](docs/model-report.md)

## AWS deployment

The lab runs the same Compose workload on one EC2 host, with S3 for artifacts and backups, ECR for images, and no
inbound ports: access is through Systems Manager port forwarding. Terraform provisions the network, instance, IAM,
storage, alarms, budget, and a nightly stop schedule; Ansible configures the host over SSM, fetches runtime secrets
from Parameter Store on the host, and verifies readiness and listeners.

The stack was provisioned, tested (smoke, demo, browser journeys, fault drills, backup/restore, load), and destroyed
in one session; a second Ansible run reported `changed=0`. Procedure: [docs/runbooks/aws-lab.md](docs/runbooks/aws-lab.md)
· results: [docs/evidence/aws](docs/evidence/aws/README.md). Applying the Terraform creates billable resources;
review the plan and estimate first.

## Repository layout

```text
apps/web/            React UI, Vitest and Playwright tests
services/api/        FastAPI control API
services/worker/     Jobs worker, outbox relay, Kafka scorer, incident detector
packages/core/       Settings, tenancy, ingestion, releases and executor, jobs, artifacts, telemetry
packages/contracts/  JSON Schemas with valid and invalid fixtures
packages/ml/         Parsing, split protocol, pipelines, evaluation, gates
packages/agent/      Assistant tools, providers, budget ledger, scenario suite
db/                  Role bootstrap and Alembic migrations (row-level security)
deploy/              Dockerfiles, Compose profiles, observability, backup/restore scripts
infra/               Terraform (bootstrap, demo) and Ansible roles
tests/               Unit, integration, streaming, resilience, performance
demo/                Data fetch, seed, smoke, walkthrough, reset, restore check
docs/                Architecture, ADRs, data card, model report, security, runbooks, evidence, screenshots
```

## Security

- Secrets are never committed. Local secrets are generated into a git-ignored `.env`; on AWS they are SecureString
  parameters fetched on the host into a `0600` file and never pass through Terraform state or Ansible output.
- Fallback values in the Compose files work only for `QF_ENV=local`/`test`. The application refuses to start in any
  other environment with a default JWT secret or database password.
- Roles are checked on every request from database memberships; JWTs carry no privileges.
- All service ports bind to `127.0.0.1` locally; the AWS security group has no inbound rules.

Threat model: [docs/threat-model.md](docs/threat-model.md) · policy: [docs/security.md](docs/security.md)

## Limitations

- AI4I 2020 is synthetic and not longitudinal; simulated device IDs are not independent experimental units.
- The delivery guarantee is at-least-once with idempotent stored predictions, not end-to-end exactly-once.
- Single PostgreSQL instance, single Kafka broker (replication factor 1), single host: no high availability.
- The locked test split has not been evaluated yet; it is reserved for a reviewed final decision.
- The demo assistant is a deterministic, clearly labeled rules provider; the Bedrock adapter has not been run live.
- The AWS session ran on a Free-plan account (`m7i-flex.large`, 8 GiB) rather than the planned `t3a.xlarge`.

## Documentation

| Document | Purpose |
| --- | --- |
| [Architecture](docs/architecture.md) | Components, tenant boundary, delivery semantics, release control |
| [Decisions](docs/adr/decisions.md) | Architecture decision record |
| [Data card](docs/data-card.md) | Source, license, features, exclusions, split protocol |
| [Model report](docs/model-report.md) | Baseline vs. candidate metrics, gates, segments |
| [Threat model](docs/threat-model.md) · [Security](docs/security.md) | Controls, tests, accepted risks |
| [Runbooks](docs/runbooks/README.md) | Operations, AWS lab, demo and workshops |
| [Evidence](docs/evidence/README.md) | Measured results and environment record |
| [Original plan](docs/plan/QualityFlow_README.md) | The implementation plan this repository follows |
| [Contributing](CONTRIBUTING.md) | Conventions for changes |

**Dataset attribution:** Matzka, S. (2020). *AI4I 2020 Predictive Maintenance Dataset.* UCI Machine Learning
Repository, <https://doi.org/10.24432/C5HS5C>. Licensed under CC BY 4.0. The dataset is downloaded at setup and is not
redistributed in this repository.
