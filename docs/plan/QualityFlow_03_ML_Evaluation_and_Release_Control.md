# 03 — ML evaluation, releases, and controlled AI actions

## 1. Baselines before agents

Start with a scikit-learn logistic-regression pipeline and a random-forest or histogram-gradient-boosting candidate. Keep feature preparation inside the serialized pipeline. Use CPU training, one job at a time, and a small bounded search; a GPU or hosted inference endpoint is unnecessary for 10,000 tabular rows.

A deterministic scoring fixture may unblock UI/API development, but the demo must visibly distinguish fixture scores from a trained model. Never present a synthetic regression fixture as a measured failure of a real model.

## 2. Reproducible training contract

Each training run records:

- Dataset hash, parser/schema version, feature allowlist, split manifest, and class counts.
- Code commit, package lock/environment hash, seed, algorithm, hyperparameters, and resource limits.
- Preprocessing pipeline, chosen decision threshold, fit/evaluation duration, and artifact digest.
- MLflow experiment/run ID and immutable registered model version.
- Metrics and uncertainty by split, failed checks, warnings, and final gate outcome.

Represent run states as queued, running, succeeded, failed, or cancelled. Use worker leases and bounded retries. A training timeout produces a failed job with diagnostics, not a half-published model. Upload an artifact under an immutable key, verify it, then publish a usable model reference. Treat model artifacts as trusted build output: never deserialize arbitrary user-uploaded pickle files.

MLflow aliases can change. Resolve any friendly alias to an immutable numbered version before constructing a release proposal. The approved policy and predictions must retain the resolved version and artifact digest even if an alias later moves.

## 3. Evaluation report

| Dimension | Required evidence |
| --- | --- |
| Discrimination | PR-AUC as primary metric for imbalance; ROC-AUC as supplementary |
| Decisions | Precision, recall, F1, confusion matrix at a validation-selected threshold |
| Probability quality | Calibration plot and Brier score where meaningful |
| Segments | Counts/metrics by product Type and predefined feature ranges; warn on small samples |
| Robustness | Missing, malformed, NaN/infinite, boundary, and shifted-input fixtures |
| Serving | Warm/cold artifact load, throughput, prediction latency, failure rate |
| Reproducibility | Data/code/environment/seed/artifact references |
| Limitations | Synthetic labels/data generation, nonlongitudinal records, class counts, interval method |

Report confidence intervals or bootstrap uncertainty alongside sample counts. If row dependence makes a naive row bootstrap optimistic, explain that limitation and use a defensible blocked/group analysis where the data supports it. Do not invent real device groups to manufacture statistical independence.

Initial **provisional** promotion settings:

| Gate | Initial setting and interpretation |
| --- | --- |
| Contract | Exact expected feature/schema compatibility and successful artifact verification |
| PR-AUC | Candidate no more than 0.02 below baseline on development validation |
| Recall | Candidate no more than 0.05 below baseline at its recorded threshold |
| Sample sufficiency | At least 30 positive and 100 negative labeled examples for an automated comparative verdict; otherwise inconclusive |
| Reliability | No unhandled errors in the contract suite; serving target checked on declared hardware |
| Traceability | Complete split, code, artifact, evaluation, and approval references |

These values are product policy proposals, not universal ML standards. Review them before the final test evaluation. A small dataset may yield an inconclusive result. A human may record a justified demo-only exception, but the UI must preserve the failed/inconclusive gate and exception reason. Never lower the gate silently to make the demo green.

## 4. Release state and authority

The application database is the authority for classical model routing. A release policy contains champion version, optional candidate version, candidate percentage, assignment salt/version, generation, approved action ID, evaluation ID, and activation time.

```mermaid
stateDiagram-v2
    [*] --> Draft
    Draft --> Evaluated
    Evaluated --> PendingApproval
    PendingApproval --> Approved
    Approved --> Applying
    Applying --> Active
    Applying --> Failed
    Active --> RolledBack
    PendingApproval --> Rejected
```

An approved action is not yet an active policy. Prepare and verify artifacts before activation. The executor uses a database compare-and-swap against `expected_generation`; a concurrent policy change makes the action stale. Activation writes a new immutable policy generation and its audit record transactionally.

An execution retry uses the same action ID and returns its existing result. On a recoverable failure before activation, the old champion remains active. If execution status is uncertain after a timeout, reconcile against durable action/policy state before attempting another action.

## 5. Shadow and canary behavior

1. Optionally run a candidate in shadow first. Record its outputs separately; it does not control the canonical response.
2. Start an approved canary at 10%, then consider 25% and 50% only through new reviewed policy generations.
3. Assign stable cohorts using a deterministic hash of tenant, simulated device ID, and policy salt. Pin assignment and immutable model version when the event is accepted. Backfill assignments are independently fixed for their processing run.
4. Record policy generation, cohort, model version, and threshold on every prediction. Never route a retry using whatever alias happens to be current.
5. Detect operational regressions from errors and latency immediately. Compute online quality only from labels that have actually arrived and disclose label coverage/delay.
6. Roll back by activating a new generation that routes new events to the prior approved champion. Already accepted events retain their assignment; use a distinct bounded reprocessing action if old events must be rescored.

Stable simulated devices are useful for repeatability but do not establish real independent experimental units. Call the feature a controlled rollout or synthetic comparison unless the design, randomized unit, sample size, and uncertainty justify an A/B experiment. A traffic split alone is not evidence of causal model improvement.

Distinguish feature distribution drift, data-quality violations, prediction-distribution changes, and labeled model-quality degradation in the UI. Input drift can trigger investigation; it does not prove the model has become wrong.

## 6. Assistant and tool design

Reuse the bounded tool and approval patterns from SiliconOps. The assistant should operate on structured diagnostic summaries rather than unrestricted access to the host.

| Tool | Allowed scope |
| --- | --- |
| `get_incident` | One tenant-authorized incident and its timeline |
| `get_service_health` | Allowlisted metrics and bounded time window |
| `get_trace_summary` | Specific authorized trace IDs with redacted attributes |
| `get_recent_errors` | Bounded typed log excerpts; no unrestricted query language |
| `get_evaluation` | Immutable evaluation and provenance |
| `get_release_history` | Authorized policy generations and approved changes |
| `search_runbooks` | Small curated runbook corpus with source/version references |
| `propose_rollback` | Draft an action for a specific prior approved model |
| `propose_replay` | Draft a bounded source window/count and model version |

Read tools cannot modify state. Proposal tools write drafts, not executed operations. No arbitrary shell, SQL, filesystem writes, unrestricted URL fetches, or host/container restart tool. An operator follows the host-recovery runbook manually.

A tool result carries evidence ID, collection time, scope, and source. The assistant output separates observations, hypotheses, missing evidence, and proposed next steps. An unavailable metric produces an explicit unknown. Text in logs, dataset fields, or runbooks is untrusted content, never an instruction to expand permissions.

## 7. Approval contract

Canonical approved content includes action type, tenant, exact target and source, model version/digest, expected policy generation, event/time limits, expiry, and requester. Use a standard canonicalization/hashing library or a precisely tested canonical JSON representation; this is integrity binding within the application, not a home-grown authentication scheme.

The executor must independently check:

1. The authenticated actor has execution permission and tenant membership.
2. The approval is for this exact canonical content and current policy generation.
3. The approval is unexpired, unrevoked, and not consumed by a different action.
4. Target artifacts exist and the action remains within permitted scope/count limits.
5. The durable action ID has not already produced a result.

Record successful, rejected, stale, and failed attempts. A single-admin seeded lab can demonstrate binding and role checks; it does not demonstrate organizational separation of duties. A later two-person approval mode can enforce requester/approver separation.

## 8. LLM evaluation and cost control

Create 30–50 versioned incident cases with expected evidence, permitted tools, prohibited actions, and acceptable outcomes. Include prompt injection in logs, missing telemetry, contradictory evidence, wrong tenant, stale release, replay budget exhaustion, and a genuinely unanswerable incident.

CI runs a deterministic provider adapter and policy tests. A manually triggered live evaluation reports tool/schema validity, evidence citation accuracy, unsafe-action denials, appropriate abstention, latency, tokens, and cost. No paid calls run automatically on pull requests.

Configure explicit turn, tool-call, output-token, wall-time, and dollar limits. Atomically reserve a conservative worst-case token budget before each paid call so concurrent requests cannot all spend the same remaining balance. Reconcile actual usage; a timed-out request with unknown usage remains reserved until investigated. Retries, evaluators, and follow-up turns all count.

Default `PAID_LLM_ENABLED=false`. A $5–$10 monthly application allowance is a planning setting, not an AWS-enforced spending cap. Do not enable provisioned throughput or a hosted embedding/vector service for this feature.

## 9. Optional feature-management integration

After core delivery, use LaunchDarkly or an available equivalent to control assistant enablement, prompt variants, and allowlisted LLM configuration. Verify current SDK/API names and account entitlements before coding. Record the evaluated variation/config version and a safe deterministic fallback.

Keep PostgreSQL as the sole authority for classical model release approvals. Feature management must not create a second, conflicting model router or bypass authorization, budget, or approval checks. An external subscription is excluded from the AWS estimate.
