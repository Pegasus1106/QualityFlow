# Runbook: AWS lab (provision, configure, stop, resume, remove)

> **Status: executed once on 2027-01-01 and destroyed** ([evidence](../evidence/aws/README.md)). On an AWS *Free plan*
> account only Free-Tier instance types launch; use `instance_type = "m7i-flex.large"` (x86_64, 8 GiB) or upgrade the
> account. For a throwaway session, a git-ignored `backend_override.tf` with `backend "local" {}` and
> `allow_destroy_with_data = true` lets `terraform destroy` remove everything. The Ansible controller runs in
> `infra/ansible/controller.Dockerfile` (includes the Session Manager plugin and AWS CLI v2). Applying it creates billable resources (planning estimate ~$20/month at 80 running
> hours with paid LLM off; see [doc 06](../plan/QualityFlow_06_AWS_Deployment_and_Costs.md)). Recheck prices in the AWS
> Pricing Calculator first. Record actual results in `docs/evidence/` and the [cost ledger](../evidence/cost-ledger.md).

## Prerequisites

- An AWS account you control, region `us-east-1`, credentials for a provisioning operator (short-lived; never committed).
- Terraform 1.17.3 (`infra/terraform/.terraform-version`), AWS CLI v2 with the Session Manager plugin, Python 3.12 for the
  Ansible controller.
- Images built and pushed to ECR by digest (`docker buildx build --push`, then record `sha256:` digests).

## 1. Bootstrap remote state (once)

```bash
cd infra/terraform/bootstrap
terraform init
terraform plan  -var owner=<you> -var state_bucket_name=qualityflow-tfstate-<account-id> -out bootstrap.tfplan
terraform apply bootstrap.tfplan        # creates a versioned, encrypted, private bucket; prevent_destroy is set
terraform output -raw backend_snippet > ../demo/backend.hcl
```

Keep the bootstrap `terraform.tfstate` somewhere safe outside the repo.

## 2. Provision the demo stack

```bash
cd infra/terraform/demo
cp terraform.tfvars.example terraform.tfvars   # owner, expires_at, optional budget_email
terraform init -backend-config=backend.hcl
terraform plan -out demo.tfplan                # review: 1 instance, 0 ingress rules, 2 buckets, 3 ECR repos, 2 alarms, 1 budget, 1 schedule
terraform apply demo.tfplan
```

## 3. Runtime secrets (operator, outside Terraform)

```bash
for k in QF_JWT_SECRET QF_POSTGRES_PASSWORD QF_OWNER_PASSWORD QF_APP_PASSWORD QF_WORKER_PASSWORD QF_MLFLOW_DB_PASSWORD QF_DEMO_PASSWORD; do
  aws ssm put-parameter --type SecureString --name "/qualityflow/demo/$k" --value "$(openssl rand -hex 32)"
done
```

## 4. Configure the host with Ansible (over SSM)

```bash
cd infra/ansible
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements-controller.txt
ansible-galaxy collection install -r requirements.yml -p ./collections
export QF_SSM_STAGING_BUCKET=$(terraform -chdir=../terraform/demo output -raw ssm_staging_bucket)
export QF_ARTIFACTS_BUCKET=$(terraform -chdir=../terraform/demo output -raw artifacts_bucket)
export QF_ECR_REGISTRY=<account>.dkr.ecr.us-east-1.amazonaws.com
export QF_PYTHON_IMAGE_DIGEST=sha256:... QF_WEB_IMAGE_DIGEST=sha256:...
ansible-playbook site.yml | tee ../../docs/evidence/ansible-run-1.txt
ansible-playbook site.yml | tee ../../docs/evidence/ansible-run-2.txt   # expect changed=0
```

Seed (synthetic demo data only) through SSM Run Command or an SSM shell:
`docker compose ... run --rm jobs python -m demo.seed --with-data`.

## 5. Access

```bash
aws ssm start-session --target <instance-id> --document-name AWS-StartPortForwardingSession \
  --parameters portNumber=8080,localPortNumber=8080
# browse http://127.0.0.1:8080
```

## Stop after work

1. Stop replay/training intake; wait for `GET /api/v1/ops/overview` to show `backlog.pending == 0`.
2. `sudo systemctl start qf-backup` and confirm a new `backups/<ts>/` in S3.
3. `sudo systemctl stop qualityflow`, then `aws ec2 stop-instances --instance-ids <id>`.
4. Confirm the public IPv4 was released and note remaining charges (EBS, S3, ECR, logs).

## Resume

Start the instance → check mounts and disk headroom → `systemctl start qualityflow` → run `make demo-smoke`
equivalent → confirm the outbox drained and no leased jobs are stuck → enable demo input.

## Remove the demo

1. Export evidence and the latest backup to a retained location.
2. `terraform plan -destroy -out destroy.tfplan` and review it.
3. Empty the artifacts bucket deliberately (current and noncurrent versions) only if you decide not to retain it;
   `force_destroy` is false on purpose.
4. `terraform apply destroy.tfplan`.
5. Inventory leftovers: EBS snapshots, ECR images, log groups, S3 multipart uploads, SSM parameters. Delete each by decision.
6. Keep the bootstrap state bucket until final cost reconciliation.
