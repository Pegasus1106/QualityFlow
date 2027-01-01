# 01 — Architecture and technology stack

## 1. Product boundary

QualityFlow is a learning and portfolio platform, not a factory controller. Its users are an engineer comparing models, an operator monitoring workflows, and a reviewer learning how the system behaves under failure. All machine identities, event times, tenants, and operational incidents are simulated unless explicitly documented otherwise.

The product should answer five questions clearly:

- Was my data accepted, rejected, or still being processed?
- Which exact data, code, and model produced this prediction?
- Why is this candidate eligible or ineligible for a rollout?
- What is failing, what evidence supports that diagnosis, and what action is safe?
- Can I reproduce the result, restore the service, and explain its cost?

## 2. Logical architecture

```mermaid
flowchart TD
    U[React dashboard] --> A[FastAPI control API]
    A --> D[(PostgreSQL)]
    A --> S[(Artifacts)]
    D --> O[Outbox relay]
    O --> K[Kafka]
    K --> W[Scoring worker]
    W --> D
    J[Training and job worker] --> D
    J --> M[MLflow]
    M --> S
    M --> D
    A --> I[Investigation assistant]
    I --> R[Read-only diagnostic tools]
    A --> X[Approved action executor]
    X --> D
```

The MLflow arrow to PostgreSQL represents a separate database and user on the same server. Artifacts are a local volume at first, then S3. The assistant proposes actions; it has no direct connection to the action executor.

OpenTelemetry instruments the API and workers. An OpenTelemetry Collector exports traces to a short-retention trace backend such as Tempo; Prometheus scrapes metrics; Grafana displays both. Keep these dependencies out of the scoring correctness path: a telemetry backend outage must not stop accepted events from being processed.

## 3. Components and ownership

| Component | Responsibility | Durable state / failure behavior |
| --- | --- | --- |
| React dashboard | Dataset import, live status, model comparison, approvals, incidents | Server remains authoritative; handle stale data and failed requests visibly |
| FastAPI | Authentication, authorization, validation, job/event acceptance, release controls | Acknowledge only after database commit; return 503 if durability is unavailable |
| PostgreSQL | Application record, tenant boundaries, jobs, outbox, predictions, policies, audit | Backed up; one server is a lab failure domain |
| Jobs worker | Dataset validation, bounded CPU training, evaluation, report generation | Leased jobs with heartbeats and attempt limits; safe to recover after worker death |
| Outbox relay | Publish committed event records to Kafka | May republish after a crash; consumer deduplicates |
| Kafka | Partitioned streaming transport, bounded retention, replay exercises | Single broker in core lab; no broker redundancy or disk-loss guarantee |
| Scoring worker | Resolve pinned artifacts, validate features, score, persist outputs | At-least-once processing with idempotent database effects |
| MLflow | Experiments, immutable numbered versions, metadata and artifact references | Operator-only interface; not an application authorization service |
| Action executor | Apply validated release changes and bounded replays | Independent role checks, approval binding, generation check, idempotent action ID |
| Assistant | Summarize evidence and suggest a bounded next step | Deterministic fixtures by default; optional metered Bedrock adapter |

Use one shared Python worker image with separate process entry points. Separate roles logically before considering separate repositories or an elaborate service mesh. Keep CPU training concurrency at one on the default cloud host.

## 4. Stack and selection rationale

| Layer | Recommended technology | Why it is included |
| --- | --- | --- |
| UI | React, TypeScript, Vite, accessible component primitives | Full-stack work, visual model comparison, approachable demo |
| UI data | TanStack Query or an equivalent small query layer | Polling, caching, cancellation, explicit loading/error states |
| API | Python 3.12, FastAPI, Pydantic, generated OpenAPI | Typed contracts and direct reuse of model/investigation libraries |
| Persistence | PostgreSQL, SQLAlchemy, Alembic, psycopg | Transactions, relational modeling, RLS, explainable query tuning |
| Jobs | PostgreSQL job table and leases | Durable work without adding another broker solely for training jobs |
| Streaming | Apache Kafka in KRaft mode, confluent-kafka client | Partitioning, lag, replay, acknowledgement and crash semantics |
| Contracts | JSON Schema in Git plus Pydantic validation | Versioned contracts without a mandatory schema-registry service |
| ML | scikit-learn, pandas, NumPy, MLflow | CPU-friendly baselines, reproducible evaluations, model lineage |
| Tests | pytest, Hypothesis where useful, Vitest, Playwright, k6 | Behavior, contracts, UI journeys, measured load |
| Observability | OpenTelemetry, Collector, Prometheus, Grafana, Tempo | Correlated traces, service metrics, reusable operational dashboards |
| Packaging | Docker, Docker Compose | Reproducible local and single-host cloud environments |
| Cloud provisioning | Terraform | Reviewable networks, IAM, instance, storage, alarms, and budgets |
| Host configuration | Ansible over AWS Systems Manager | Repeatable Linux/container configuration and practical Ansible evidence |
| CI/CD | GitHub Actions, Ruff, mypy, image scanning | Lint, types, tests, reviewed artifacts, controlled delivery |
| Optional AI | Amazon Bedrock through a provider adapter | Live investigation capabilities with application-level cost controls |

Select exact compatible versions in milestone M0 and commit lock files and image digests. Do not use floating `latest` tags. Validate the Kafka client/broker, MLflow client/server, OTel exporters, and database-driver combinations together. Pin the Ansible collection as well as Ansible itself.

## 5. Deployment profiles

### Local core

Run UI, API, PostgreSQL, and a jobs worker first. Add Kafka/relay/scoring and MLflow as the next profiles. Add observability separately so an older laptop can run only what the current task needs.

Target a machine with roughly 16 GiB available to Docker for the full profile and 25–40 GB free disk. These are planning assumptions: measure container memory during M0 and M4. A laptop with less memory should use reduced telemetry retention and the core profile, rather than silently swapping through a performance test.

### AWS demo

Run the same Compose workload on one t3a.xlarge Linux instance. Use S3 for durable artifacts and logical backups, ECR for images, and Systems Manager for remote access. No public inbound application, Kafka, database, MLflow, or Grafana ports. The browser reaches the reverse proxy through a local SSM port-forward.

Suggested initial memory ceilings, subject to measured tuning:

| Service group | Approximate ceiling |
| --- | ---: |
| OS, container runtime, SSM, filesystem cache reserve | 2.5 GiB |
| PostgreSQL, including connection/work-memory budget | 1.5 GiB |
| Kafka JVM and process overhead | 2 GiB |
| API and reverse proxy | 1 GiB |
| Scoring worker and relay | 1 GiB |
| One training/job worker | 2 GiB |
| MLflow | 1 GiB |
| Collector, Prometheus, Grafana, Tempo combined | 2 GiB |
| Unallocated operating headroom | 2 GiB |

Avoid assuming a container memory limit equals a process heap setting. Leave space for Kafka native memory, PostgreSQL connections, and page cache. Queue training while a serious load test runs if the host would otherwise contend for CPU.

### Optional Kubernetes exercise

After the AWS lab passes, deploy selected services into local kind with Helm, readiness/liveness probes, resource requests/limits, and a migration job. Keep stateful workloads simple and explicitly non-HA. Do not run kind and the full Compose stack simultaneously on a small laptop. EKS is a separate, budgeted extension.

## 6. Security and trust boundaries

- Use a maintained authentication/JWT library and short-lived demo sessions. Do not implement cryptographic primitives. Seed named demo accounts; avoid public account registration in the core.
- Roles: viewer reads results; engineer imports data, starts jobs, and proposes changes; admin approves/applies changes. Derive tenant membership server-side, never from an untrusted request body.
- Every tenant-owned table carries `tenant_id`. Use a non-owner application role without `BYPASSRLS`; enforce RLS and use `FORCE ROW LEVEL SECURITY` where appropriate. Set trusted tenant context with `SET LOCAL` inside each transaction and test connection-pool reuse.
- MLflow, Grafana, and database administration remain operator-only. Application RLS does not automatically protect artifacts exposed through an unrestricted MLflow UI. Namespace S3 keys and broker topics/records deliberately.
- The cloud VM instance profile is a coarse, host-level trust boundary. It is not per-container IAM isolation. Keep sensitive optional actions in a separately scoped operator workflow; consider task/pod roles only in a later deployment architecture.
- No application container mounts the Docker socket. The assistant receives no general shell, SQL console, filesystem writer, or unrestricted HTTP fetcher.
- Bind approvals to immutable action content, tenant, target version, expected policy generation, expiry, and actor permissions. Reject stale or modified actions.
- Do not log secrets, bearer tokens, raw prompts containing sensitive material, or customer data. Use synthetic public input and document its license.

## 7. Repository blueprint

| Planned path | Contents |
| --- | --- |
| `apps/web/` | React application and browser tests |
| `services/api/` | FastAPI routes, auth, application services |
| `services/worker/` | Jobs, relay, scoring, approved action processes |
| `packages/contracts/` | Schemas, generated types, compatibility fixtures |
| `packages/ml/` | Preprocessing, models, evaluation, artifact loading |
| `packages/agent/` | Tool contracts, evidence collection, policies, provider adapter |
| `db/migrations/` | Application migrations and RLS policies |
| `infra/terraform/` | Bootstrap and demo environment modules |
| `infra/ansible/` | Inventory, roles, playbooks, collection lock |
| `deploy/compose/` | Core, streaming, observability, AWS overrides |
| `tests/` | Integration, security, resilience, and performance suites |
| `demo/` | Seed manifests, deterministic scripts, workshop fixtures |
| `docs/` | Architecture, decisions, contracts, runbooks, measured evidence |

Every CLI or `make` target mentioned in this plan is an interface to implement. None is assumed to exist yet.
