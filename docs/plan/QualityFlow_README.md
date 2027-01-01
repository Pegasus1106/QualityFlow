# QualityFlow implementation plan

**Prepared for:** Tejas Uttare  
**Plan date:** December 31, 2026  
**Status:** Proposed implementation; no application, benchmark, or AWS deployment is represented as complete.

QualityFlow is a full-stack ML platform for simulated manufacturing-quality operations. It accepts machine readings, runs versioned predictions, compares models, controls releases, and helps an engineer investigate incidents with a bounded AI assistant. Its strongest portfolio value is the connection between software engineering, streaming, ML evaluation, cloud operations, and customer-facing product delivery.

Build one convincing workflow before adding infrastructure: **ingest → predict → inspect → compare → approve → release → detect a regression → investigate → approve rollback → recover**.

## Read the plan

| File | Contents |
| --- | --- |
| [Architecture and stack](QualityFlow_01_Architecture_and_Stack.md) | Component boundaries, topology, stack, security, deployment profiles, scope decisions |
| [Data, API, and streaming contracts](QualityFlow_02_Data_API_and_Streaming_Contracts.md) | Dataset integrity, schemas, endpoints, idempotency, outbox, replay, database design |
| [ML evaluation and release control](QualityFlow_03_ML_Evaluation_and_Release_Control.md) | Training, metrics, registry, canaries, approvals, assistant safeguards |
| [Implementation milestones](QualityFlow_04_Implementation_Milestones.md) | Work packages, dependencies, hours, acceptance gates, critical path |
| [Testing and observability](QualityFlow_05_Testing_and_Observability.md) | Test pyramid, CI, fault drills, performance targets, dashboards, recovery |
| [AWS deployment and costs](QualityFlow_06_AWS_Deployment_and_Costs.md) | Terraform, Ansible, IAM, backups, price assumptions, monthly scenarios, cleanup |
| [Demo, runbooks, and career evidence](QualityFlow_07_Demo_Runbooks_and_Career_Evidence.md) | Resettable demo, operating procedures, evidence, job alignment, resume guidance |
| [Sources and decisions](QualityFlow_08_Sources_and_Decisions.md) | Official references, architecture decisions, risks, unresolved validation tasks |

The Markdown files use relative links and can be read together after extracting the accompanying ZIP.

## Recommended scope

**Core:** React/TypeScript, Python/FastAPI, PostgreSQL, Kafka, scikit-learn, MLflow, Docker Compose, OpenTelemetry, Prometheus/Grafana, Terraform, Ansible, GitHub Actions, and an optional Bedrock-backed incident assistant.

**Default AWS shape:** One 16 GiB EC2 instance running the lab services, S3 artifacts/backups, ECR images, and access through Systems Manager. Keep paid LLM calls disabled until the last implementation phase. Use local deterministic assistant fixtures throughout CI.

**Defer:** EKS, managed Kafka, managed PostgreSQL, GPU training, Redis, a vector database, multi-region replication, real factory integrations, and equipment control. Add gRPC, local Kubernetes/Helm, LaunchDarkly, QuickSight, or FinOps only after the core demo passes its acceptance tests.

## Definition of a successful first release

1. A new developer starts the local system from documented commands and imports the licensed dataset with a reproducible manifest.
2. The UI shows a durable ingestion receipt, prediction history, dataset health, and the exact model version used.
3. Baseline and candidate evaluations are reproducible; the UI displays class imbalance, sample counts, and limitations.
4. Duplicate submissions and recoverable worker/broker failures do not silently lose accepted events or duplicate stored predictions.
5. An engineer approves a version-pinned canary, observes an injected operational regression, and rolls back with an auditable action.
6. The assistant cites actual diagnostic evidence, cannot execute arbitrary code, and cannot change releases without a valid approval.
7. A fresh AWS lab can be configured through Terraform and Ansible, restored from backup, and stopped or removed using a documented runbook.
8. A short video, architecture diagram, measured test report, and resettable workshop make the project easy to review.

These are acceptance goals, not achieved results. The single-host lab is not a highly available production deployment.

## Effort and operating budget

| Item | Planning estimate |
| --- | --- |
| Core engineering | 128–180 hours |
| Core plus 25% contingency | 160–225 hours |
| Calendar at 20 hours/week | Approximately 8–12 weeks |
| Local application with paid LLM calls off | No AWS usage required; existing computer/electricity excluded |
| AWS lab, 80 running hours/month, including a $5–$10 LLM allowance | Approximately $25–$30 before contingency; budget $35–$40 |
| AWS lab, 730 running hours/month, same low traffic assumptions | Approximately $126–$131 before contingency; budget $160–$170 |

See the [cost model](QualityFlow_06_AWS_Deployment_and_Costs.md) for rates, persistent charges, exclusions, and formulas. Prices are planning inputs as of December 31, 2026, not a spending cap or quotation.

## First five implementation tasks

1. Create the repository, decision log, threat model, and exact dependency lock files.
2. Verify the dataset license/schema and commit its download instructions and content hash, not an unexplained CSV copy.
3. Define the event, prediction, evaluation, and release contracts before implementing endpoints.
4. Build one vertical slice with React, FastAPI, PostgreSQL, and a deterministic baseline prediction; postpone Kafka until this works.
5. Add real contract and tenant-isolation tests before expanding the workflow.

Reuse patterns from your existing SiliconOps approval and investigation work. Spend new effort on Kafka failure semantics, MLflow, database tuning, telemetry, Ansible, and release controls. Do not copy proprietary internship code, credentials, datasets, or customer information.
