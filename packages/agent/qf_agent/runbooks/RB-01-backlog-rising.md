---
id: RB-01
title: Backlog rising
version: 1
keywords: backlog outbox lag kafka admission disk
---
Trigger: oldest pending outbox record older than 60 s for 2 minutes, or pending above 1,000.

1. Confirm input rate, accepted rate, oldest outbox age, Kafka lag, and scorer throughput.
2. Check broker/database availability and free disk; inspect one correlated failing trace.
3. Pause or reduce the simulator before increasing capacity. Respect admission limits.
4. Restore the identified dependency or restart the affected worker using the operator procedure.
5. Reconcile accepted versus processed/DLQ/outstanding records; verify the backlog drains without duplicate keys.
6. Stop and escalate if disk pressure or ambiguous offsets threaten safe recovery.
