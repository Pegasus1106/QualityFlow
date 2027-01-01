# M0 environment and compatibility record

Recorded 2027-01-01. Exact Python pins: [requirements/lock.txt](../../requirements/lock.txt) (generated in
`python:3.12.16-slim` with `pip freeze`). Web pins: `apps/web/package-lock.json`. Terraform provider:
`infra/terraform/*/.terraform.lock.hcl`. Ansible collections: `infra/ansible/requirements.yml`.

## Container images (pulled digests)

| Image | Digest |
| --- | --- |
| python:3.12.16-slim | `sha256:df5f432ededef71dda688441d1e57f631b2427541ac6cce5cf65da41745d3f76` (pinned in Dockerfiles) |
| postgres:17.12-trixie | `sha256:00bac32e99d4924150fa2a55aa5ae7ef0cea493b04f9484af55219ca20152a57` |
| apache/kafka:4.3.2 | `sha256:852a0d49fc4e656b022e7f23785411802c9a088c78a7c5e39f33969de9c227a7` |
| prom/prometheus:v3.17.0 | `sha256:a6f2ddb4d32d78318cb4b13444db5bc15121785be19b74599ae1067a9a20761c` |
| grafana/grafana:13.4.1 | `sha256:5733544633c2af3000acf7cb689848aaa9a87f8562d15e3f27b3f0f1341263a7` |
| grafana/tempo:2.10.11 | `sha256:e9b87299373f864bcab2ec24e7c65a02569128587f7db375fd2f6d7a0cd2a745` |
| otel/opentelemetry-collector-contrib:0.167.0 | `sha256:f563e1c93442c64c14b6922c9ec92ef611b74af509987e17014e685d64f2b8d0` |
| hashicorp/terraform:1.17.3 | `sha256:6d6999dfef9c3b8c2e2b34bd13cd8c5f856b17565933d505c62add4893891a0f` |

Compose files reference tags; record the digests above in the release manifest and deploy by digest on AWS
(the Ansible role refuses tag-only deploys). Pinning every Compose image by digest is a remaining task.

## Compatibility findings

| Finding | Resolution |
| --- | --- |
| scikit-learn 1.10 and numpy 2.6 require Python ≥ 3.12; the host had 3.11 and 3.15 | All Python runs in the 3.12.16 image |
| scikit-learn 1.10 deprecates `LogisticRegression(C=…)` | Search space uses `alpha = 1/C`; tests run with `-W error::FutureWarning` |
| jsonschema checks `date-time` only with optional extras | Explicit RFC 3339 check in `qf_contracts.validate` |
| SQLAlchemy 2.1 `postgresql://` now selects psycopg 3; the MLflow image ships psycopg2 | MLflow URI uses `postgresql+psycopg2://` |
| MLflow 3.19 default server used ~1.5 GiB idle (Huey job runner) | `MLFLOW_SERVER_ENABLE_JOB_EXECUTION=false`, `--workers 1` → 370 MiB |
| confluent-kafka delivery reports did not expose produced headers reliably | Outbox ID bound per message in the delivery callback; test asserts outbox is marked |
| `FORCE ROW LEVEL SECURITY` also applies to the table owner | Owner-only SELECT policy on `outbox` for the `SECURITY DEFINER` backlog function |
| nginx cached the API container IP after recreation (502 to the UI) | Docker DNS resolver with a variable upstream |
| Two uvicorn workers split Prometheus counters | One process per container (ADR-020) |

## Measured memory (idle → 10 events/s, MiB)

| Service | Idle | Peak at 10 events/s | Plan ceiling |
| --- | ---: | ---: | ---: |
| Kafka | 555 | 852 | 2,048 |
| MLflow (job runner off) | 370 | — | 1,024 |
| API | 175 | 175 | 768 (API + proxy 1,024) |
| Scorer / relay / jobs | ~146–152 each | 152 | 512 / 512 / 2,048 |
| PostgreSQL | 95 | 131 | 1,536 |
| OTel Collector / Tempo | 44 / 22 | — | 256 / 512 |

## Cross-service trace sample

Trace `3315191e6bb25cc1af1549adad4e1767` in Tempo: `qf-api POST /api/v1/events` → `qf-api fastapi.endpoint` →
`qf-scorer score.kafka` (context carried in the Kafka `traceparent` header). The same trace ID is stored on the
`ingest_events` and `predictions` rows and shown on the receipt.
