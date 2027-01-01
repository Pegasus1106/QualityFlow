---
id: RB-03
title: Database or host recovery
version: 1
keywords: database postgres host restore backup recovery outage dependency
---
1. Stop admission/replays and preserve diagnostic evidence.
2. Decide whether a service restart is sufficient or data restoration is necessary.
3. Restore the selected logical backup into an isolated environment first when possible (`make restore-check`).
4. Reconcile jobs, outbox, assignments, predictions, action state, and Kafka offsets before resuming.
5. Run a known prediction and a tenant-isolation smoke test.
6. Report the actual data-loss window and recovery time; never hide a gap behind a green health endpoint.

The assistant has no restart, shell, or restore tool. These steps are performed by an operator.
