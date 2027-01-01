---
id: RB-02
title: Candidate regression
version: 1
keywords: candidate canary regression rollback latency errors candidate_regression scoring_failures
---
Trigger: candidate scoring error rate above 1% (minimum 20 events) or candidate p95 latency above 3x champion.

1. Identify active generation, versions, cohort, event window, and label availability.
2. Separate service errors/latency from distribution drift and labeled quality changes.
3. Collect the evaluation and release evidence; do not infer missing labels.
4. Propose rollback to a known approved champion, bound to the current generation.
5. Obtain valid admin approval and execute the action idempotently.
6. Verify new assignments use the new generation. Past assignments remain unchanged; rescoring needs a separate
   bounded backfill action.
