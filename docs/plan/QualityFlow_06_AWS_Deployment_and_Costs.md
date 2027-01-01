# 06 — AWS deployment and estimated costs

**Estimate date:** December 31, 2026  
**Region:** US East (N. Virginia), `us-east-1`  
**Currency:** USD, before taxes  
**Billing assumptions:** Linux On-Demand, no free-tier benefit, promotional credit, Reserved Instance, or Savings Plan assumed.

This file is a deployment design and estimate. It does not provision resources or authorize an AWS charge. Recheck region availability and the AWS Pricing Calculator before implementation. Actual costs depend on runtime, retention, request counts, image sizes, network use, model choice, and account settings.

## 1. Recommended lab topology

```mermaid
flowchart TD
    O[Operator laptop] --> S[Systems Manager session]
    S --> E[EC2 Compose host]
    E --> B[(S3 artifacts and backups)]
    E --> C[ECR images]
    E --> L[CloudWatch logs and alarms]
    E -. optional .-> A[Bedrock]
    T[Terraform and Ansible] --> E
    T --> R[(Separate S3 state and staging)]
```

- One t3a.xlarge instance: 4 vCPU, 16 GiB memory, Amazon Linux or another explicitly supported Linux AMI.
- Encrypted gp3 storage totaling 50 GB: for example, 20 GB root and 30 GB application data. Budget both for the whole month even when the host stops.
- One public subnet, internet gateway, and auto-assigned public IPv4 for outbound package/image/SSM access. No inbound security-group rules by default. No NAT gateway, ALB, EKS, RDS, or MSK.
- Browser access through SSM local port-forward to a loopback-bound reverse proxy. The cloud host is not a publicly browsable demo URL. Use a video/live walkthrough for reviewers.
- S3 for model/data artifacts and logical backups; ECR for private images; minimal CloudWatch logs/alarms. Self-host Kafka, PostgreSQL, MLflow, and the observability stack on the VM.
- Set T3 CPU credit mode explicitly to **standard**. This avoids Unlimited surplus-credit charges but may throttle sustained work after credits are exhausted. Measure credit balance and CPU contention; select a different instance only after revising the estimate.

This is one failure domain. It is intentionally a low-cost lab, with no multi-AZ service availability claim. Moving stateful services to managed products would require a new architecture and cost model.

## 2. Terraform scope and state

Use a small bootstrap stack to create the Terraform state bucket. Enable versioning, encryption, blocked public access, and narrowly scoped access. Configure native S3 state locking with `use_lockfile` using a compatible pinned Terraform version. Keep bootstrap state recovery documented; avoid making the environment depend on state storage that its own destroy operation removes.

The demo stack should manage network, security group, instance/profile, EBS volumes, ECR, application buckets, log groups, two alarms, budget notifications, and a tagged shutdown mechanism. Tag resources with `Project=QualityFlow`, `Environment=demo`, `Owner`, and `ExpiresAt`.

Separate these S3 purposes:

| Bucket/prefix | Settings and purpose |
| --- | --- |
| Terraform state | Versioned, encrypted, private; preserve deliberately during application teardown |
| Artifacts/backups | Versioned, encrypted, private; immutable artifact keys; defined current/noncurrent lifecycle |
| Ansible SSM staging | Separate bucket with versioning disabled, private, short lifecycle, controller-scoped access; do not transfer secrets |

Do not put secrets in Terraform variables/resources that write plaintext into state. A resource marked sensitive still exists in state. Provision runtime secret values through a separate operator procedure and a managed parameter/secret store; the baseline can use standard SSM Parameter Store SecureString parameters within current limits, with encryption choice/requests reviewed before deployment. Avoid customer-managed KMS keys unless required and separately budgeted.

## 3. Ansible implementation

Use the official `amazon.aws.aws_ssm` connection plugin. Verify its requirements in the pinned collection: the controller needs AWS credentials, Session Manager plugin, and S3 transfer permissions; the instance needs SSM Agent, suitable IAM, outbound connectivity, and required transfer utilities. An SSM connection still uses an S3 bucket for transferred modules/files.

The plugin documentation warns that transferred content may persist in bucket version history. Use the separate nonversioned transient staging bucket, avoid transferring secrets through this channel, and verify cleanup. A lifecycle rule is a fallback, not a guarantee of immediate deletion.

Suggested roles:

1. `base`: OS updates, time synchronization, SSM health, restricted user/directories, log rotation.
2. `container_runtime`: pinned Docker/Compose, daemon logging limits, service enablement.
3. `qualityflow_config`: versioned nonsecret Compose/config files, image digests, systemd unit, volume mounts.
4. `qualityflow_secrets`: runtime retrieval on the host using its scoped identity; files owned appropriately with mode 0600; no values in output.
5. `qualityflow_backup`: bounded logical-dump/upload script and timer, retention, restore checks.
6. `qualityflow_verify`: readiness checks, disk/memory headroom, no unwanted listeners, expected release manifest.

Run configuration twice. The second run should have no unexpected changes. Ansible idempotence does not replace an application health test. Avoid `shell` tasks where an idempotent module works; use explicit handlers and carefully bounded commands where necessary.

## 4. IAM and remote access

| Identity | Minimum intended scope |
| --- | --- |
| Provisioning operator | Reviewed Terraform scope in the demo account/environment; no credentials committed |
| CI deployment role | OIDC trust limited to intended repository/ref/environment; image publish/deploy permissions separated where practical |
| EC2 instance profile | SSM core connectivity, exact artifact prefixes, selected parameter names, logs; optional Bedrock only when enabled |
| Ansible controller | SSM session/command access to tagged host, scoped temporary S3 object access |
| Application users | Product roles and tenant scope; no AWS account credentials |

Require IMDSv2, encrypt EBS, and restrict metadata access as feasible. An instance profile is shared host trust: do not describe it as per-container IAM. Never expose PostgreSQL, Kafka, MLflow, Grafana, Prometheus, or a Docker API to the internet. Private application access still requires application authorization.

SSM Session Manager for EC2 connections has no additional session charge under the referenced service model; related logs, S3 transfer, data transfer, and optional Systems Manager features can incur costs. This estimate does not enable advanced paid operations or interface VPC endpoints.

## 5. Storage, backups, and recovery

Bound the 30 GB application volume before load testing: roughly 4 GB Kafka/DLQ, 5 GB PostgreSQL plus monitored WAL headroom, 3 GB short-lived telemetry, 2 GB temporary backup/export work, and at least 20% free space, with remaining space reserved for growth. These are initial allocations, not quotas automatically enforced by Docker. Root-volume image layers/logs have their own 20 GB budget and rotation/pruning rules.

Use consistent logical PostgreSQL dumps for both application and MLflow metadata plus an artifact manifest identifying immutable S3 objects. Back up before migrations and after significant demo work, and at least daily while the host runs. Schedule retention for 7 recent daily backups and selected releases within the 10 GB average S3 assumption; measure compressed sizes. Expire noncurrent S3 versions deliberately so versioning does not bypass retention.

An EBS snapshot is useful supplementary protection, but a live snapshot alone is not proof of a transactionally consistent database/artifact backup. Test restoring into fresh volumes/databases, then reconcile events, predictions, policies, audit records, MLflow metadata, and artifact hashes. Resume/rebuild Kafka transport only from documented durable sources and outbox reconciliation; do not assume an old broker offset is correct for a restored database.

Provisional RPO is 24 hours and RTO 30 minutes for the small lab, conditional on functioning backups and measured restore performance. A stopped host does not run its backup timer. Back up and verify before stopping after important work.

## 6. Monthly cost model

Official rate references are linked below and in the [source register](QualityFlow_08_Sources_and_Decisions.md). Allowance lines are planning reserves, not unit-price quotations. The S3 amount is a blended small-workload estimate and must include versions/backups within the stated average footprint.

### Baseline: 80 running hours per month

| Line item | Quantity and planning rate | Monthly estimate |
| --- | --- | ---: |
| EC2 t3a.xlarge | 80 h × $0.1504/h | $12.032 |
| gp3 EBS | 50 GB-month × $0.08; baseline IOPS/throughput only | $4.000 |
| Public IPv4 | 80 h × $0.005/h; automatic address released on stop | $0.400 |
| S3 Standard storage | 10 GB average × $0.023/GB-month | $0.230 |
| S3 write requests | 5,000 × $0.005/1,000 | $0.025 |
| S3 read requests | 50,000 × $0.0004/1,000 | $0.020 |
| ECR private storage | 3 GB average × $0.10/GB-month | $0.300 |
| Cost Explorer API | 30 requests × $0.01, primary billing view | $0.300 |
| CloudWatch | $1 allowance: small log volume/retention plus two standard metric alarms | $1.000 |
| Network egress | $1 allowance for low-volume demo traffic, approximately 10 GB or less; reconcile actual route/rate | $1.000 |
| Snapshot/automation/miscellaneous | $1 allowance; no large retained snapshot history or paid add-ons | $1.000 |
| **Infrastructure subtotal, paid LLM off** | | **$20.307 ≈ $20.31** |
| Optional Bedrock calls | Explicit application allowance; default disabled | **$5–$10** |
| **With optional LLM allowance** | | **$25.31–$30.31** |
| **With 25% contingency** | | **$31.63–$37.88** |
| **Recommended working budget** | Round up for small unmodeled usage | **$35–$40/month** |

The CloudWatch allowance is intended for about 1 GB of ingestion, short retention, and two standard alarms. It is not permission to export unlimited debug logs. Additional custom metrics, Logs Insights scans, traces, alarms, or ingestion can exceed it.

### Runtime scenarios

All scenarios keep the same 50 GB EBS, 10 GB average S3, 3 GB ECR, request counts, and small allowances. They are low-traffic scenarios; an always-on service with much more traffic/logging requires higher variable costs.

| EC2 running hours/month | Infrastructure, paid LLM off | Add $5–$10 LLM allowance | Including 25% contingency |
| --- | ---: | ---: | ---: |
| 40 | $14.09 | $19.09–$24.09 | $23.86–$30.11 |
| 80 | $20.31 | $25.31–$30.31 | $31.63–$37.88 |
| 730 | $121.32 | $126.32–$131.32 | $157.90–$164.15 |

For 730 hours, budget roughly **$160–$170/month** under these assumptions. The 730-hour convention is an annual monthly average, not the number of hours in every calendar month.

If the VM is stopped for the entire month and cost polling/traffic are disabled, EBS ($4), S3 (~$0.28), ECR (~$0.30), plus retained logs/alarms/snapshots can still total roughly **$5–$8/month**. Deleting the instance does not automatically delete all retained volumes, snapshots, object versions, repositories, or logs. An Elastic IP retained while stopped would add address charges; the baseline does not allocate one.

### Formulas

```text
S3 = 10 × 0.023 + (5000 / 1000) × 0.005 + (50000 / 1000) × 0.0004
   = 0.275 dollars/month

Fixed monthly inputs = EBS 4 + S3 0.275 + ECR 0.30 + Cost Explorer 0.30
                     + CloudWatch 1 + network allowance 1 + miscellaneous 1
                     = 7.875 dollars

Infrastructure(h) = h × (0.1504 + 0.005) + 7.875
With LLM          = Infrastructure(h) + chosen allowance
Contingency       = 1.25 × With LLM
```

Retained storage is modeled for a full month. Real AWS prorating and service-specific billing increments may differ slightly from these planning formulas.

## 7. LLM cost estimate and limits

Select an available low-cost Bedrock model/inference profile during M6, then record its exact model ID, region/profile scope, access requirements, input/output rates, and access date in the cost ledger. The $5–$10 figure is a **budget allowance**, not a promise about a particular Claude/Nova model price or number of investigations.

```text
Call cost = input_tokens / 1,000,000 × input_rate_per_million
          + output_tokens / 1,000,000 × output_rate_per_million

Monthly model cost = sum(all calls, retries, tool-loop turns, evaluations)
```

For illustration only, 100 investigations with 3 calls each, 3,000 input and 500 output tokens per call, consume 900,000 input and 150,000 output tokens. Price that workload as `0.9 × input_rate + 0.15 × output_rate`; use current verified rates rather than assuming a specific model cost. Prompt caching, cross-region/global profiles, extra reasoning tokens, multimodal input, and provisioned capacity can change billing and must be modeled if enabled.

Keep CI on a fake adapter. Use an application budget ledger with atomic reservations and explicit daily/monthly limits, and review the AWS bill. AWS Budget notifications and application limits are not universal hard spending caps; delayed billing, other principals, and usage outside the application can still accrue charges.

## 8. Cost controls and exclusions

- Implement a host shutdown timer and an account-level tagged shutdown schedule with a narrow stop permission. Test it; a tag alone does nothing. Include the tiny scheduler/function usage in the miscellaneous allowance and reprice if usage grows.
- Use actual/forecast budget notifications at sensible thresholds such as $20/$30/$40 for the part-time scenario. Notifications require a working destination configured by the operator; this plan sends none.
- Automatically stop the demo outside agreed sessions, with an explicit extension path. Save a verified backup before a planned shutdown.
- Limit Kafka/telemetry/log retention, image history, S3 versions, and replay rates. Cache cost data; every paginated Cost Explorer API request can be billable.
- Avoid Unlimited CPU-credit mode, unnecessary cross-AZ/cross-region transfers, and always-on endpoints.
- Do not add EKS merely to host the demo. Standard-support control-plane pricing alone is $0.10/hour, about $73 at 730 hours, before worker compute, storage, load balancers, and networking.

Excluded: AWS Support plans, domain registration/public DNS/HTTPS publishing, NAT/ALB/interface endpoints, managed RDS/MSK, EKS, SageMaker endpoints/training, GPUs, customer-managed KMS key charges, large snapshots, Databricks, QuickSight subscriptions/embedding, LaunchDarkly subscriptions, GitHub paid seats/Actions overages, local hardware/electricity, taxes, and real customer traffic. If any is added, update the estimate before deployment.

## 9. Deployment, stop, and teardown procedure

These are procedures to implement and rehearse, not actions performed by this plan.

**Deploy:** Verify prices/account/region → validate Terraform plan → apply selected demo resources → Ansible configure → fetch runtime secrets → migrate compatibly → deploy image digests → seed demo → health/security/smoke checks → record release and cost baseline.

**Stop after work:** Stop replay/training intake → drain or record outstanding jobs/outbox → take/verify backup if state changed → stop Compose cleanly → stop EC2 → confirm its automatic public IPv4 was released → inspect remaining resources and costs.

**Resume:** Start host → verify volumes/mounts and disk headroom → validate service health → reconcile leased jobs/outbox/consumer state → run smoke event → enable demo input.

**Remove demo:** Export evidence/backups to an explicitly retained location → inspect Terraform destroy plan → remove workload resources → separately inventory retained volumes, snapshots, ECR images, log groups, S3 current/noncurrent objects and multipart uploads, and any static addresses → retain or delete each deliberately. Preserve Terraform state until final reconciliation. A destructive deletion needs its own operator decision during implementation.

## 10. Rate references

- [EC2 T3/T3a rates](https://aws.amazon.com/ec2/instance-types/t3/) — t3a.xlarge Linux/Unix US East On-Demand input.
- [EBS pricing](https://aws.amazon.com/ebs/pricing/) and [AWS gp3 cost guidance](https://docs.aws.amazon.com/prescriptive-guidance/latest/optimize-costs-microsoft-workloads/ebs-migrate-gp2-gp3.html) — $0.08 storage planning input; verify regional rate at deployment.
- [VPC public IPv4 pricing](https://aws.amazon.com/vpc/pricing/) — standard public IPv4 address hourly input.
- [S3 pricing](https://aws.amazon.com/s3/pricing/) and [AWS solution cost example](https://docs.aws.amazon.com/solutions/latest/automated-security-response-on-aws/cost.html) — storage/request planning inputs.
- [ECR pricing](https://aws.amazon.com/ecr/pricing/) — private storage input; in-region transfers have separate documented treatment.
- [Cost Explorer pricing](https://aws.amazon.com/aws-cost-management/aws-cost-explorer/pricing/) — primary billing view API request input.
- [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/) — verify log/metric/alarm usage against the allowance.
- [Systems Manager pricing](https://aws.amazon.com/systems-manager/pricing/) — EC2 Session Manager and related-feature boundaries.
- [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/) — current model/profile rates must be selected later.
- [EKS pricing](https://aws.amazon.com/eks/pricing/) — optional control-plane comparison.
- [AWS Pricing Calculator](https://calculator.aws/) — create an updated account/region-specific estimate before deployment.
