# Model report: baseline vs candidate (validation split)

Measured 2027-01-01 on the reference laptop (see [evidence](evidence/README.md)). Both models were trained by the jobs
worker from the verified AI4I CSV with seed 42. Retraining from scratch after a demo reset reproduced every metric below
exactly (for example PR-AUC 0.7171368539505972 on both runs).

| | Baseline `logreg:v1` | Candidate `hgb:v1` |
| --- | --- | --- |
| Algorithm | Logistic regression, class-balanced | Histogram gradient boosting |
| Search (validation PR-AUC) | alpha 10 → 0.402, 1 → 0.369, 0.1 → 0.367 | depth 3/lr .05 → 0.664, 3/.1 → 0.603, **6/.05 → 0.717**, 6/.1 → 0.702 |
| Selected | alpha = 10 (C = 0.1) | max_depth 6, learning_rate 0.05 |
| Validation counts | 45 positive / 1,955 negative | same split manifest |
| **PR-AUC (primary)** | **0.402** (95% block-bootstrap CI 0.277–0.542) | **0.717** (0.574–0.815) |
| ROC-AUC | 0.899 (0.840–0.942) | 0.975 (0.940–0.992) |
| Threshold (max F1 on validation) | 0.871 | 0.064 |
| Precision / Recall / F1 | 0.607 / 0.378 / 0.466 | 0.569 / 0.733 / 0.641 |
| Recall 95% CI | 0.229–0.547 | 0.600–0.841 |
| Confusion (tn fp fn tp) | 1944 11 28 17 | 1930 25 12 33 |
| Brier score | 0.082 | 0.012 |
| Fit time (worker) | 0.13 s | 0.50 s |
| Cold artifact load / single-row p95 | 0.5 ms / 1.5 ms | 11.0 ms / 2.1 ms |
| Verdict | `inconclusive`: no trained baseline existed when it was evaluated, so comparative gates could not run | `pass` against `logreg:v1` |

## Gates applied to the candidate

| Gate | Setting | Result |
| --- | --- | --- |
| Sample sufficiency | ≥ 30 positive and ≥ 100 negative | pass (45 / 1,955) |
| Contract | feature schema + artifact digest verified | pass |
| Traceability | dataset hash, split manifest, code version, seed, artifact digest | pass |
| PR-AUC vs baseline | candidate ≥ baseline − 0.02 | pass (0.717 vs 0.402) |
| Recall vs baseline | candidate ≥ baseline − 0.05 | pass (0.733 vs 0.378) |

## Segments (validation)

| Segment | Rows | Positive | Baseline PR-AUC / recall | Candidate PR-AUC / recall | Warning |
| --- | ---: | ---: | --- | --- | --- |
| type=L | 1,208 | 33 | 0.442 / 0.394 | 0.767 / 0.758 | — |
| type=M | 611 | 10 | 0.427 / 0.400 | 0.708 / 0.800 | — |
| type=H | 181 | 2 | 0.085 / 0.000 | 0.196 / 0.000 | only 2 positives; not reliable |

## Reading these numbers

- The candidate is better on this split by a margin wider than both confidence intervals overlap at PR-AUC, but the
  intervals come from a moving-block bootstrap (block of 50 rows) over 45 positives. They are wide and can still be
  optimistic if rows are dependent in ways the block size does not capture.
- The candidate's low threshold (0.064) reflects uncalibrated-but-sharp scores from boosting on a rare class; the
  reliability bins are in the UI's comparison view.
- The H segment has two positives. No conclusion about H is supported.
- These are results on synthetic data. They say nothing about real machines.

## Not yet done

The locked test split has not been evaluated. Per the plan, review these gates first, then run
`POST /api/v1/models/{id}/final-evaluation` (admin) once per version, or use the "Evaluate locked test" button on the
Models page. After that, test results must not drive further model iteration.
