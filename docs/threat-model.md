# Threat model

Scope: the local lab and the planned single-host AWS lab. Assets, in order: tenant data isolation, integrity of release
routing and approvals, integrity of model artifacts, availability of accepted events, the LLM budget, and secrets.

| # | Threat | Control | Verified by |
| --- | --- | --- | --- |
| T1 | A user reads or writes another tenant's data by ID | RLS on every tenant table under a NOBYPASSRLS role; tenant from server-side membership | `test_cross_tenant_reads_are_not_found`, `test_rls_blocks_cross_tenant_write`, `test_other_tenant_admin_cannot_execute` |
| T2 | Tenant context leaks through pooled connections | Transaction-local `set_config`; no session-level settings | `test_pooled_connection_does_not_leak_tenant_context` |
| T3 | Client spoofs tenant, model, or generation | Schema forbids server fields (`additionalProperties: false`) | contract fixtures `client_supplied_*` |
| T4 | Tampered or misrouted Kafka record scores under the wrong tenant | Envelope checked against committed assignment under the envelope tenant; mismatch quarantined | `test_tampered_envelope_is_quarantined_not_scored` |
| T5 | Privilege escalation by role | Role re-read per request; engineer/admin checks at route and in executor; denied attempts recorded | `test_roles_and_unapproved_execution`, `test_viewer_cannot_*` |
| T6 | Approval reused for different content, stale policy, or after expiry | Digest of canonical content, expected generation CAS, expiry, one action per proposal | `test_modified_content_*`, `test_stale_generation_is_rejected`, `test_expired_approval_is_rejected`, `test_execute_is_idempotent` |
| T7 | Corrupted or swapped model artifact activates | SHA-256 verified on every load and before activation; immutable keys | `test_corrupt_candidate_artifact_blocks_activation`, `test_missing_artifact_*` |
| T8 | Deserializing attacker-controlled pickles | Only worker-produced artifacts are loaded; uploads are CSV parsed as text | design; `qf_core.artifacts` |
| T9 | Prompt injection in logs or incident text triggers actions | No mutating tools; one draft proposal max; drafts require engineer submit + admin approval | scenarios S11–S17; `test_regression_is_detected_investigated_and_rolled_back` |
| T10 | Concurrent LLM calls overspend | Atomic conditional reservation; unknown usage stays reserved | `test_budget_reservations_are_atomic_under_concurrency` |
| T11 | Duplicate or lost accepted events | Outbox, unique keys, contiguous offsets, DLQ-before-commit | `tests/streaming`, fault drills |
| T12 | Audit history edited by the application | INSERT/SELECT only grants | `test_app_role_cannot_modify_audit_history` |
| T13 | Secrets in code, state, logs | Local defaults only for `QF_ENV=local`; AWS secrets fetched on-host from SSM Parameter Store into 0600 files; `no_log`; log redaction of password/token keys | review; Ansible `qualityflow_secrets` |
| T14 | Exposed admin surfaces (DB, Kafka, MLflow, Grafana) | All Compose ports bound to 127.0.0.1; AWS SG has no ingress; Ansible asserts no non-loopback listeners | `qualityflow_verify` role (not yet run on AWS) |
| T15 | Demo fault injection used outside the demo | Requires admin, `QF_ENV` local/demo/test, and an `is_demo` tenant; every injection audited and labeled | `test_viewer_cannot_inject_faults` |
| T16 | Demo reset destroys the wrong data | Requires local/demo env, `is_demo` tenant, and a confirmation flag repeating the slug; prints counts first | `demo/reset.py` |

## Accepted risks and boundaries

- A PostgreSQL superuser or the table owner role bypasses these controls; they are operator roles.
- The single-admin demo shows approval binding, not separation of duties. A two-person mode is not implemented.
- The EC2 instance profile is shared by all containers on the host. It is not per-container IAM.
- MLflow has no authentication in this lab and exposes experiment metadata to anyone who can reach port 5000 on loopback.
- Local demo passwords and the JWT secret have committed defaults for `QF_ENV=local`. Override them for anything else.
- The assistant's deterministic provider is rule-based. The Bedrock adapter's injection resistance has not been measured.
