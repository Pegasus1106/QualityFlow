# Data card: AI4I 2020 Predictive Maintenance

| Field | Value |
| --- | --- |
| Source | UCI Machine Learning Repository, https://archive.ics.uci.edu/dataset/601/ai4i (DOI 10.24432/C5HS5C) |
| License | Creative Commons Attribution 4.0 International (CC BY 4.0) |
| Attribution | Matzka, S. (2020). AI4I 2020 Predictive Maintenance Dataset. UCI Machine Learning Repository. |
| Origin | **Synthetic.** Generated to resemble milling-machine data. Labels come from the generator, not field failures. |
| Rows | 10,000 |
| Download SHA-256 (zip) | `f601f14294bcf190f9d720676b7f0aea46a26cde9ab8ebc7b4f8174d9d26b252` |
| CSV SHA-256 | `dc6630cd9b1f0f853922fad78a1b6436570d3f1ec863f1dd5c4340ac56bc8a8e` |
| Retrieved | 2027-01-01 (`make fetch-data` re-downloads and verifies both hashes) |
| Committed to repo | No. Only the manifest [data/ai4i.manifest.json](../data/ai4i.manifest.json) |
| Parser | `ai4i-csv-parser/1` (`packages/ml/qf_ml/data.py`) |

## Features and exclusions

| Source column | Feature | Rule |
| --- | --- | --- |
| Type | `type` | Categorical L / M / H; anything else rejected |
| Air temperature [K] | `air_temperature_k` | Finite, 250–350 |
| Process temperature [K] | `process_temperature_k` | Finite, 250–400 |
| Rotational speed [rpm] | `rotational_speed_rpm` | Finite, 0–5000 |
| Torque [Nm] | `torque_nm` | Finite, 0–200 |
| Tool wear [min] | `tool_wear_min` | Finite, 0–1000 |
| Machine failure | target | Stored in `dataset_labels`, never in `dataset_rows` or the scoring envelope |
| UDI, Product ID | excluded | Identifiers |
| TWF, HDF, PWF, OSF, RNF | excluded | Failure modes derived from the target (leakage) |

The numeric bounds are broad engineering plausibility limits. They are not the training distribution. An event inside the
bounds but outside the champion's training range is accepted with a visible `OUT_OF_TRAINING_RANGE` warning.
Unknown columns in a CSV and unknown keys in an event are rejected.

## Split protocol `blocked_source_order_60_20_20/v1`

| Split | Rows | Positive | Negative |
| --- | ---: | ---: | ---: |
| train (rows 0–5999) | 6,000 | 255 | 5,745 |
| validation (6000–7999) | 2,000 | 45 | 1,955 |
| test, locked (8000–9999) | 2,000 | 39 | 1,961 |

- Source row order is not a measured timestamp. The blocked split is a conservative exercise for source-order
  dependence, not chronological validation.
- Scalers and encoders are fit on train only (`test_preprocessing_fits_on_train_only`). Hyperparameters and the decision
  threshold are selected on validation only.
- The test split is locked: it is not shown in development views and can be evaluated once per model version
  (unique index `evaluations_one_final_test`). It has **not** been evaluated yet.
- Validation has 45 positives. That clears the 30-positive sufficiency gate, but recall estimates are still coarse:
  one missed positive moves recall by 2.2 points.

## Simulated streaming

Replays turn dataset rows into events with new deterministic event IDs (`uuid5(job, row)`), simulated device IDs
(`sim-device-NNNN` = row mod N), and simulated `observed_at` times. A stable simulated device does not create a real
longitudinal history or an independent experimental unit. Replayed rows are transport fixtures; they are not new ML evidence.
