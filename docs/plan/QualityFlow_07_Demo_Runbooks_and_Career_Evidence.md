# 07 — Demo, operating runbooks, and career evidence

## 1. Product presentation

Present QualityFlow as a working engineering system with a clear user, not a collection of service logos. The opening screen should explain: “Compare predictive-maintenance models, observe streaming predictions, and control changes with auditable approvals.” Place a visible badge that the data and machine stream are simulated.

Core screens:

| Screen | User outcome |
| --- | --- |
| Overview | See whether ingestion, scoring, and labels are healthy |
| Datasets | Understand validation, provenance, split counts, and limitations |
| Live workflow | Follow receipts through queued/processed/failed states |
| Models | Compare baseline and candidate with counts, metrics, and failed gates |
| Releases | Inspect pinned versions/cohorts and propose or approve a change |
| Incidents | Review evidence, assistant uncertainty, and bounded proposals |
| Audit | Reconstruct who requested, approved, executed, or rejected a change |

Include loading, empty, permission-denied, delayed-label, partial-outage, and failed-request states. Use keyboard-accessible controls, readable charts, visible units, and restrained animation. A reset should be explicit and safe, not a hidden SQL command used to repair the demo mid-presentation.

## 2. Five-to-seven-minute demonstration

| Time | Action | Engineering point |
| --- | --- | --- |
| 0:00–0:45 | Show problem, synthetic-data badge, architecture, healthy overview | Clear scope and user need |
| 0:45–1:30 | Submit a small replay; open a receipt and correlated trace | Durable acceptance and end-to-end visibility |
| 1:30–2:30 | Compare two model versions and explain an inconclusive/failed gate | Evaluation rigor and provenance |
| 2:30–3:15 | Approve a version-pinned canary | Controlled change, reproducible routing |
| 3:15–4:15 | Inject a labeled demo latency/error fault | Observable failure and honest diagnosis |
| 4:15–5:15 | Assistant collects evidence and proposes a rollback | Bounded tools, uncertainty, no arbitrary execution |
| 5:15–6:15 | Approve and execute; inspect recovery and audit history | Approval binding, idempotency, rollback semantics |
| 6:15–7:00 | Show test report, measured limits, cost, and shutdown procedure | Operational ownership |

Do not depend on training from scratch during a short demo. Seed two fully traceable precomputed runs with their artifacts, manifests, and reports. Provide an optional longer workshop that trains a new model. If a candidate genuinely performs worse, show the rejected comparison rather than fabricating a promotion.

Injected service failures must be marked as demo faults. Keep test-only controls disabled outside the named demo environment and authorized admin role. A no-paid-LLM mode should replay deterministic assistant tool/output fixtures with a visible “fixture” badge; never imply those are live model responses.

## 3. Reset and workshop interfaces

Implement the following command interfaces or equivalent scripts; these commands do not yet exist:

```text
make bootstrap       # verify tools and install locked dependencies
make dev-core        # start UI/API/DB/job worker
make dev-full        # add Kafka, MLflow, and telemetry
make seed-demo       # seed named tenant, artifacts, policies, and fixtures
make demo-smoke      # one complete non-destructive workflow
make test            # local fast tests
make test-integration
make test-resilience
make benchmark       # explicit measured workload; not a CI default
make backup
make restore-check   # restore into a separate disposable environment
make demo-reset      # explicit demo-only confirmation required
make stop
```

Reset is allowed only for a configured demo tenant/environment. It should reject ambiguous or production-like targets, display what will be removed, stop writers, reset dependent state consistently, re-seed from versioned manifests, and verify health. It must not blindly delete AWS buckets, Terraform state, or retained evidence.

### Workshop A — Ingestion and data quality

Submit valid CSV, unknown feature, missing required value, and duplicate event. Ask the participant to explain each receipt/error and find the responsible schema/log. Success is a corrected input and one canonical stored prediction.

### Workshop B — Model comparison

Inspect split counts and leakage controls, run a bounded candidate training job, compare metrics and uncertainty, and explain why promotion passed, failed, or remained inconclusive. Success includes knowing when the data cannot support a strong conclusion.

### Workshop C — Incident and rollback

Start a small canary, inject an operational fault, follow the trace/alert, request an investigation, review the proposed action, attempt one stale approval, then execute a valid rollback. Success includes seeing a rejected unsafe action and a preserved audit trail.

## 4. Runbook templates

Each runbook should have trigger, scope, preconditions, diagnosis, safe action, verification, escalation/stop condition, and evidence fields. No runbook should hide destructive cleanup inside a normal health check.

### RB-01 — Backlog rising

1. Confirm input rate, accepted rate, oldest outbox age, Kafka lag, and scorer throughput.
2. Check broker/database availability and free disk; inspect one correlated failing trace.
3. Pause or reduce the simulator before increasing capacity. Respect admission limits.
4. Restore the identified dependency or restart the affected worker using the operator procedure.
5. Reconcile accepted versus processed/DLQ/outstanding records; verify backlog drains without duplicate keys.
6. Escalate to manual investigation if disk pressure or ambiguous offsets threaten safe recovery.

### RB-02 — Candidate regression

1. Identify active generation, versions, cohort, event window, and label availability.
2. Separate service errors/latency from distribution drift and labeled quality changes.
3. Collect the evaluation and release evidence; do not infer missing labels.
4. Propose rollback to a known approved champion, bound to the current generation.
5. Obtain valid admin approval and execute the action idempotently.
6. Verify new assignments use the new generation. Past assignments remain unchanged; reprocessing needs a separate action.

### RB-03 — Database or host recovery

1. Stop admission/replays and preserve diagnostic evidence.
2. Determine whether a service restart is sufficient or data restoration is necessary.
3. Restore the selected logical backup and verify artifact manifests in an isolated environment first when possible.
4. Reconcile jobs, outbox, assignments, predictions, action execution state, and Kafka offsets before resuming.
5. Run a known prediction and tenant-isolation smoke test.
6. Report actual data-loss window and recovery time; never hide a gap behind a green health endpoint.

### RB-04 — Cost unexpectedly increasing

1. Inspect tagged resources, EC2 runtime, public addresses, volume/snapshot retention, and object versions.
2. Check logs, Cost Explorer polling, model calls/retries, and any added endpoints or managed products.
3. Disable paid assistant calls, stop simulation/training, and stop the host if no active demo requires it.
4. Preserve necessary evidence/backups; review deletions separately.
5. Update the usage ledger and revise the estimate with the actual billing source.

## 5. Evidence package

| Artifact | Minimum contents |
| --- | --- |
| Quickstart | Prerequisites, exact commands, expected healthy output, teardown |
| Architecture/ADRs | Why this shape, failure domains, alternatives, approval authority |
| Data card | License, synthetic origin, feature exclusions, split/class counts, limitations |
| Model report | Parameters, seeds, metrics, uncertainty, version/digest, validation protocol |
| Performance report | Hardware/config, offered/accepted/processed rate, latency distribution, errors, resource graphs |
| Fault report | Drill IDs, timeline, receipts/offset reconciliation, failures and fixes |
| Security note | Tenant/role checks, approval negatives, secrets boundaries, known risks |
| Infrastructure evidence | Redacted plan, Ansible second-run recap, restore report, actual cost |
| Demo assets | 5–7 minute video, screenshots, workshop/reset instructions |

Commit source and reproducible fixtures. Avoid uploading credentials, raw state files, private customer data, account identifiers where unnecessary, or large regenerated artifacts. Use downloadable release assets or a documented artifact manifest for larger outputs.

## 6. Alignment to the roles you shared

| Job family / examples | QualityFlow evidence | What it does not establish |
| --- | --- | --- |
| ML platform / Tesla | React model UI, Python APIs, MLflow lineage, evaluation, Kafka monitoring | Expert production scale or actual manufacturing deployment |
| Applied AI / Micron, Loop, Goaly, Phenom | Bounded tools, evaluations, agent workflows, full-stack delivery, human oversight | Model pretraining/RL research, computer vision/audio expertise, or edge hardware work |
| DevOps / Rakuten, RevSpring, Imprivata, NWN | Terraform, Ansible, CI/CD, Linux, containers, alerts, runbooks | Years of production operations, every named monitoring vendor, or datacenter experience |
| CI/test infrastructure / Everpure | Failure tests, reproducible images, CI gates, Python tooling | Physical drive/testbed fleet administration, firmware engineering |
| Backend / Verkada, Lyft, Agiliti | API contracts, relational schema/indexing, Kafka, async processing, tests | One year of production backend tenure or every required datastore |
| FDE / Zendesk, Eulerity, YO AI Labs | Data validation, integrations, troubleshooting, workshops, clear demos | Real customer delivery unless someone actually uses it and that use is documented |
| Demo engineering / LaunchDarkly | Polished resettable app, workshops, optional config integration | Vendor certification or paid-platform experience without implementation |
| Infrastructure/network / Akron, Nasdaq, Accelya | Cloud networking, telemetry, incident handling, Linux and automation | Campus routing/switching, real trading/airline operations, physical network appliances |
| Senior/architect / Brooksource, GCH | Architecture tradeoffs, FinOps extension, decisions and documentation | Required professional tenure, production technical-lead authority, or organizational scope |
| Cloud security / Utah | IAM/RLS, CI scans, container controls, audit, bounded remediation | Wiz administration, SOC incident response, or audited compliance |

This project cannot resolve language requirements, relocation availability, graduation criteria, or visa restrictions. Tailor applications honestly; do not use a broad project to claim every employer's product ecosystem.

## 7. Resume and interview use

Keep existing projects until QualityFlow provides stronger implemented and measured evidence. For DevOps roles, retain your Multi-AZ infrastructure project if QualityFlow has not yet completed its AWS/Ansible/recovery milestones. For ML platform roles, QualityFlow becomes more useful after model comparison, Kafka, and evaluation work is complete.

Use completed work only. Example bullet templates after validation:

- “Built a React/FastAPI ML platform with Kafka ingestion, PostgreSQL-backed idempotency, and immutable MLflow model tracking; processed **[measured volume/rate]** at **[measured p95]** on **[declared hardware]**.”
- “Implemented version-pinned canary releases and approval-bound rollback; verified **[actual drill count]** crash/security scenarios with **[measured reconciliation outcome]**.”
- “Provisioned an AWS demo with Terraform and idempotent Ansible configuration; demonstrated backup restoration in **[measured time]** at **[observed monthly or session cost]**.”

These are templates with placeholders, not claims to paste today. Label it as a personal project, distinguish local tests from AWS runs, and explain limitations without inflating scale or calling simulated traffic real users.
