# 08 — Sources, decisions, risks, and validation register

## 1. Research basis

Official documentation and AWS rate pages were reviewed for this plan on **December 31, 2026**. Documentation can change. Recheck exact APIs, supported versions, regional availability, and unit prices during M0/M5/M6. The architecture, effort estimates, performance targets, gate thresholds, and allowances are design proposals, not facts guaranteed by these references.

| ID | Primary source | Used for |
| --- | --- | --- |
| S01 | [UCI AI4I 2020 dataset](https://archive.ics.uci.edu/dataset/601/ai4i) | Synthetic origin, dataset size, variables, attribution/license verification |
| S02 | [MLflow self-hosting](https://mlflow.org/docs/latest/self-hosting/) | Tracking/registry storage and deployment choices |
| S03 | [MLflow registry workflows](https://www.mlflow.org/docs/latest/ml/model-registry/workflow/) | Numbered model versions and mutable aliases |
| S04 | [Apache Kafka design](https://kafka.apache.org/41/design/design/) | Acknowledgements, delivery, ordering, offset/durability tradeoffs; consult docs matching the pinned release |
| S05 | [PostgreSQL EXPLAIN](https://www.postgresql.org/docs/current/using-explain.htm) | Query plans and execution measurement |
| S06 | [Ansible playbooks](https://docs.ansible.com/projects/ansible/latest/playbook_guide/playbooks_intro.html) | Declarative configuration workflow |
| S07 | [Ansible AWS SSM connection](https://docs.ansible.com/projects/ansible/latest/collections/amazon/aws/aws_ssm_connection.html) | Controller/instance requirements, S3 file staging, version-history warning |
| S08 | [Terraform S3 backend](https://developer.hashicorp.com/terraform/language/backend/s3) | Native locking and state configuration |
| S09 | [OpenTelemetry demo architecture](https://opentelemetry.io/docs/demo/architecture/) | Cross-service telemetry integration reference |
| S10 | [LaunchDarkly AI SDK documentation](https://launchdarkly.com/docs/sdk/ai) | Optional runtime AI configuration; names/SDKs may evolve |
| S11 | [AWS EC2 T3/T3a](https://aws.amazon.com/ec2/instance-types/t3/) | US East Linux t3a.xlarge specification and $0.1504/hour input |
| S12 | [AWS EBS pricing](https://aws.amazon.com/ebs/pricing/) | gp3 storage/performance model |
| S13 | [AWS gp3 cost guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/optimize-costs-microsoft-workloads/ebs-migrate-gp2-gp3.html) | $0.08/GB-month planning input; recheck region |
| S14 | [AWS VPC pricing](https://aws.amazon.com/vpc/pricing/) | Standard public IPv4 $0.005/hour input |
| S15 | [AWS S3 pricing](https://aws.amazon.com/s3/pricing/) | Storage and request billing structure |
| S16 | [AWS solution cost example](https://docs.aws.amazon.com/solutions/latest/automated-security-response-on-aws/cost.html) and [guide PDF](https://docs.aws.amazon.com/pdfs/solutions/latest/automated-security-response-on-aws/automated-security-response-on-aws.pdf) | S3 $0.023/GB-month, $0.005/1,000 writes, $0.0004/1,000 reads planning inputs; corroborating low-volume CloudWatch examples |
| S17 | [AWS ECR pricing](https://aws.amazon.com/ecr/pricing/) | Private storage $0.10/GB-month input |
| S18 | [AWS Cost Explorer pricing](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/pricing/) | Primary billing view $0.01/API request input |
| S19 | [AWS CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/) | Logs, alarms, and usage categories behind the $1 allowance |
| S20 | [AWS Systems Manager pricing](https://aws.amazon.com/systems-manager/pricing/) | EC2 Session Manager versus separately billed features |
| S21 | [AWS Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) | Model-specific pricing to select during implementation; no model token rate is assumed in this plan |
| S22 | [AWS EKS pricing](https://aws.amazon.com/eks/pricing/) | Standard-support $0.10/cluster-hour comparison |
| S23 | [AWS Pricing Calculator](https://calculator.aws/) | Deployment-time estimate refresh |
| S24 | [PostgreSQL row security](https://www.postgresql.org/docs/current/ddl-rowsecurity.html) | Application-role restrictions, owner/superuser bypass, and FORCE RLS boundary |
| S25 | [AWS burstable instance standard mode](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/burstable-performance-instances-standard-mode.html) | CPU credits and baseline throttling assumptions |

No external music, proprietary internship code, or private customer data is needed for this project.

## 2. Architecture decision register

| ADR | Decision | Reason / revisit condition |
| --- | --- | --- |
| 001 | Local-first vertical slice, then streaming | Validate user workflow/contracts before distributed failure modes |
| 002 | PostgreSQL is the application system of record | Transactional acceptance, approvals, lineage, and auditable joins |
| 003 | Transactional outbox with at-least-once Kafka processing | Explicit crash semantics; avoid unsafe database/broker dual writes |
| 004 | Immutable model versions pinned in assignments | Mutable aliases cannot silently alter retries or approved releases |
| 005 | MLflow separate database/user and operator boundary | Useful experiment tooling without assuming tenant authorization it does not provide |
| 006 | CPU tabular models and public synthetic data | Low cost and realistic scope; no unsupported forecasting claim |
| 007 | One-host AWS lab, not managed HA services | Affordable operating evidence; revisit for actual production needs |
| 008 | Terraform infrastructure, Ansible host configuration | Clear separation and new hands-on configuration-management evidence |
| 009 | Bounded assistant with separate action executor | Evidence gathering cannot itself mutate releases or run a shell |
| 010 | PostgreSQL owns classical model release policy | Avoid split authority with MLflow aliases or feature flags |
| 011 | Optional LaunchDarkly limited to assistant configuration | Demonstrate feature management without bypassing release/security controls |
| 012 | No default vector DB, Redis, Temporal, GPU, or EKS | Each dependency must solve a demonstrated problem; existing agent skills can be reused |
| 013 | Polling before SSE/WebSockets | Simpler reliable UI; revisit only if measured UX warrants streaming updates |
| 014 | No public inbound access in baseline | Lower exposure and avoid unbudgeted public hosting complexity |
| 015 | Paid LLM disabled in CI and by default | Reproducible tests and explicit budget control |

For each ADR implemented in the repository, add context, alternatives, consequences, implementation commit, and evidence. A plan decision becomes confirmed only after its assumptions survive testing.

## 3. Risk register

| Risk | Likely consequence | Mitigation / trigger |
| --- | --- | --- |
| Scope spread across too many technologies | Incomplete demo despite many containers | Enforce milestone gates; one stretch feature at a time |
| Synthetic/imbalanced data overclaimed | Misleading model-quality story | Data card, class counts, uncertainty, label separation, honest split limitations |
| Single-host memory/disk/CPU contention | Unstable demo and misleading benchmarks | Resource/retention budgets, standard CPU credits, measured baseline, train concurrency 1 |
| Incorrect offset/outbox recovery | Lost or duplicate logical results | Fault-injection tests and receipt-to-result reconciliation |
| Tenant context leaks through pooling | Cross-tenant access | RLS under real app role, transaction-local context, pooled reuse tests |
| Model alias/config changes after approval | Unreproducible or unauthorized rollout | Resolve immutable version and bind expected generation/digest |
| LLM executes or recommends unsupported changes | Unsafe action or fabricated diagnosis | Read-only tools, evidence references, abstention tests, separate validated executor |
| Concurrent LLM requests exceed balance | Unexpected spend | Atomic reservations, bounded turns/retries, manual live runs, billing review |
| Artifacts and metadata restored inconsistently | Unusable models or missing audit links | Immutable artifacts, manifests, tested logical restore and reconciliation |
| Cloud costs continue while host stopped | Budget surprise | Persistent-cost ledger, lifecycle rules, shutdown and teardown inventory |
| Dependency/API changes | Integration delays | Exact pins, compatibility spike, source links, bounded upgrades |
| UI fails during live demo | Reviewer cannot see engineering work | Seeded artifacts, deterministic fixtures, smoke/reset rehearsal, local/video fallback |

## 4. Open validation tasks

These do not block writing the plan. Resolve them during implementation instead of assuming success:

1. **M0:** Confirm laptop memory, Docker disk allocation, package/OS compatibility, exact pins, and dataset licensing/download checksums.
2. **M0/M3:** Inspect class counts by split; freeze the evaluation protocol and provisional gates before consulting locked test results.
3. **M1/M2:** Validate transaction isolation/locking for consistent release assignments and idempotent concurrent acceptance.
4. **M2:** Confirm Kafka producer/client settings, poll behavior, topic retention, and tested offset recovery for the selected version.
5. **M3:** Confirm MLflow artifact serving/auth boundary and immutable version/digest resolution with the chosen client/server versions.
6. **M4:** Measure the full-profile resource footprint, disk growth, actual performance, restore duration, and alert thresholds.
7. **M5:** Confirm AWS account/region access, AMI/instance availability, current prices, budget destination, SSM connectivity, transient bucket behavior, and IAM scope.
8. **M5:** Create an updated calculator estimate and choose intentionally retained backup/state resources before cloud deployment.
9. **M6:** Select an accessible Bedrock model/profile, verify live token rates, and test usage reconciliation before enabling paid calls.
10. **Stretch:** Confirm LaunchDarkly entitlements/SDKs or QuickSight costs before adding those integrations.

## 5. Maintaining the plan

Update decisions and measured results with each milestone. Preserve a distinction between planned target, measured local result, measured AWS result, and observed user feedback. Record failed tests and scope changes alongside successes. Replace cost allowances with actual usage once available, but keep the original assumptions so reviewers can understand why the estimate changed.
