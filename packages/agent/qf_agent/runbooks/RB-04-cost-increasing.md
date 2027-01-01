---
id: RB-04
title: Cost unexpectedly increasing
version: 1
keywords: cost budget billing llm tokens aws spend
---
1. Inspect tagged resources, EC2 runtime, public addresses, volume/snapshot retention, and object versions.
2. Check logs, Cost Explorer polling, model calls/retries, and any added endpoints or managed products.
3. Disable paid assistant calls (`QF_PAID_LLM_ENABLED=false`), stop simulation/training, stop the host if idle.
4. Preserve necessary evidence/backups; review deletions separately.
5. Update the usage ledger and revise the estimate with the actual billing source.
