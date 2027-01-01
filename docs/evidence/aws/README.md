# AWS lab session: 2027-01-01 (provisioned, tested, destroyed)

| Item | Value |
| --- | --- |
| Account / region | <account-id> (`default` profile, IAM user `<iam-user>`) / us-east-1 |
| Instance | `m7i-flex.large` (2 vCPU, 8 GiB, x86_64), Amazon Linux 2023. The account is on the AWS Free plan, which rejected `t3a.xlarge`/`t4g.xlarge` (`InvalidParameterCombination: not eligible for Free Tier`) |
| State | Local Terraform state (ephemeral session via git-ignored `backend_override.tf`), so teardown left no state bucket |
| Timeline (UTC) | apply 07:37 → host online 07:43 → Ansible 07:44–08:03 → tests 08:05–08:17 → destroy 08:18:54–08:19:47 |
| Instance lifetime | ~40 minutes |

## Results

| Check | Result | Evidence |
| --- | --- | --- |
| `terraform plan` / `apply` | 38 resources; 0 inbound security-group rules; IMDSv2 required | — |
| Ansible over SSM, configuration roles | Second run `ok=35 changed=0 failed=0` (idempotent) | [ansible-run-1.txt](../ansible-run-1.txt), [ansible-run-2.txt](../ansible-run-2.txt) |
| Deploy by digest | New Python image digest rolled out by Ansible (`changed=2`: rendered compose file, service restart) | [ansible-deploy-2.txt](../ansible-deploy-2.txt) |
| Public exposure | `<public-ip>` ports 8000, 8080, 5432, 9092: all timed out from the internet; access only via SSM port forwarding | — |
| Seed + training on the host | AI4I fetched and hash-verified on EC2; `logreg` and `hgb` trained; artifacts written to S3 under immutable keys | — |
| Smoke | SMOKE OK (duplicate, 409, 422, viewer 403, cross-tenant 404) | [smoke.txt](smoke.txt) |
| Scripted demo | canary → stale approval rejected → DEMO FAULT → detector incident (66 s) → fixture investigation → rollback | [walkthrough.json](walkthrough.json) |
| Browser journeys (through SSM tunnel) | 4/4 passed | [e2e.txt](e2e.txt) |
| Fault drills on the host | 5/5 passed; F07 returned 503 while PostgreSQL was stopped; zero duplicates | [fault-drills.json](fault-drills.json) |
| Backup to S3 + restore into a disposable DB | PASS in 6.7 s: 6/6 counts, 4/4 artifacts re-verified from S3, known prediction re-scored identically | [restore-check.json](restore-check.json) |
| Ingestion, 10 events/s × 120 s (client on the host) | 1,200 accepted / 1,200 processed / 0 rejected; API p95 22.6 ms; end-to-end p95 242 ms, max 1,253 ms | [benchmark-10eps-120s.json](benchmark-10eps-120s.json) |
| Teardown | `Destroy complete! Resources: 38 destroyed`; 7 SSM parameters deleted; no instances, volumes, snapshots, EIPs, buckets, ECR repos, log groups, alarms, schedules, IAM roles, or budgets remain | below |

## Fixes found only by running on AWS

Free-plan instance restriction; `credit_specification` is invalid for non-T instances; Ansible handlers ran after
verification (added `flush_handlers`); journald drop-in directory missing; PostgreSQL could not read a root-only init
directory; the image lacked `data/ai4i.manifest.json`; ECR login on the host; ARM Compose binary URL; restore-check
depended on a source checkout; seeding needed the SSM-held demo password.

## Cost

Not yet visible in billing (it lags up to 24 h). Estimate for ~40 min of m7i-flex.large (Free Tier eligible), 50 GB gp3,
one public IPv4, ~0.6 GB in ECR/S3: **under $0.10 on-demand**, likely covered by Free-plan credits. Check
Billing → Bills tomorrow and record the actual figure in [cost-ledger.md](../cost-ledger.md).
