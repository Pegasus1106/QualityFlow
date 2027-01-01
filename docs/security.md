# Security note

See the [threat model](threat-model.md) for the control-to-test mapping. This note covers operating policy.

## Roles

| Role | Can | Cannot |
| --- | --- | --- |
| viewer | Read receipts, predictions, models, evaluations, releases, incidents, audit | Submit events, upload, train, propose, approve, execute, inject faults |
| engineer | + submit events, upload datasets, replay, label, train, propose, submit assistant drafts, request investigations | Approve, execute, final test evaluation, demo faults |
| admin | + approve/reject exact content, execute, final test evaluation, demo faults (demo tenant only) | Bypass the executor's generation/digest/expiry checks |

## Secrets

- Local: `make env` writes random secrets to a git-ignored `.env` (mode 600). Compose fallback values are non-secret
  placeholders that the application accepts only for `QF_ENV=local`/`test`.
- AWS (planned): SSM Parameter Store SecureString under `/qualityflow/demo/`, created by the operator outside Terraform,
  fetched on the host by `/usr/local/sbin/qf-fetch-secrets` into `/opt/qualityflow/secrets/runtime.env` (0600).
  Values never pass through Terraform state, user data, the Ansible controller, or the SSM staging bucket.

## Paid LLM

`QF_PAID_LLM_ENABLED=false` everywhere by default, including CI. The Bedrock provider refuses to start unless paid calls
are enabled, a model ID is set, and non-zero verified token prices are configured. Before each call it atomically reserves
`max_input_tokens × input_rate + max_output_tokens × output_rate`. The monthly limit (default $5) is an application
setting, not an AWS-enforced cap. No live Bedrock call has been made from this repository.

## Image scanning policy

`main` builds an SPDX SBOM and runs Trivy. Fixable CRITICAL findings fail the build. An exception requires an entry in
this file with: CVE, affected image, reason, owner, and expiry date. There are no exceptions today. A clean scan is not
proof that the software is free of vulnerabilities.
