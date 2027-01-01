# Runbooks

The four operational runbooks are versioned Markdown in the assistant's curated corpus, so the assistant cites the same
text an operator follows:

| ID | Runbook | Trigger |
| --- | --- | --- |
| RB-01 | [Backlog rising](../../packages/agent/qf_agent/runbooks/RB-01-backlog-rising.md) | Oldest pending > 60 s for 2 min, or pending ≥ 1,000 |
| RB-02 | [Candidate regression](../../packages/agent/qf_agent/runbooks/RB-02-candidate-regression.md) | Candidate error rate > 1% (≥ 20 events) or p95 > 3× champion |
| RB-03 | [Database or host recovery](../../packages/agent/qf_agent/runbooks/RB-03-database-host-recovery.md) | Dependency down, restore needed |
| RB-04 | [Cost unexpectedly increasing](../../packages/agent/qf_agent/runbooks/RB-04-cost-increasing.md) | Budget notification or unexpected bill |

Other procedures:

- [AWS lab: provision, configure, stop, resume, remove](aws-lab.md)
- [Demo script and workshops](demo-and-workshops.md)

## Local recovery quick reference

| Symptom | Check | Safe action |
| --- | --- | --- |
| Receipts stay `accepted` | `GET /api/v1/ops/overview` → `backlog`; `docker compose ps relay kafka` | Start the relay/Kafka; the outbox drains on its own |
| Receipts stay `queued` | scorer logs; Prometheus `qf_consumer_lag_messages` | Restart the scorer; redelivery is idempotent |
| `intervention_required` | `GET /api/v1/ops/dlq`, receipt `last_error` | Fix the cause, then an approved backfill with `only_failed` |
| API returns 503 `DEPENDENCY_UNAVAILABLE` | `docker compose ps postgres` | Start PostgreSQL; nothing was accepted while it was down |
| API returns 503 `BACKLOG_LIMIT` | backlog ≥ 10,000 | Restore delivery (RB-01); do not raise the limit to hide it |
| Restore needed | `make restore-check` first | Restore into a disposable DB, reconcile, then plan the real restore (RB-03) |
