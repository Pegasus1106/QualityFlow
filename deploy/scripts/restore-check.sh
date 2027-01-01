#!/usr/bin/env bash
# Restore the newest (or given) backup into a disposable PostgreSQL container and reconcile.
# Never touches the running stack's database. Usage: deploy/scripts/restore-check.sh [backups/<ts>]
set -euo pipefail
B=${1:-$(ls -d ${QF_BACKUP_DIR:-backups}/*/ | sort | tail -1)}
B=${B%/}
NAME=qf-restore-check-$$
NET=qf-restore-$$
START=$(date +%s)
echo "restore-check from $B"
SHA=$(command -v sha256sum || echo "shasum -a 256")
( cd "$B" && $SHA -c SHA256SUMS )
docker network create "$NET" >/dev/null
cleanup() { docker rm -f "$NAME" >/dev/null 2>&1 || true; docker network rm "$NET" >/dev/null 2>&1 || true; rm -rf "$B/.restore-artifacts"; }
trap cleanup EXIT
docker run -d --name "$NAME" --network "$NET" -e POSTGRES_PASSWORD=restore -v "${QF_DB_INIT_DIR:-$PWD/db/init}:/docker-entrypoint-initdb.d:ro" \
  postgres:17.12-trixie >/dev/null
for i in $(seq 1 60); do docker exec "$NAME" pg_isready -U postgres -d qualityflow >/dev/null 2>&1 && break; sleep 1; done
sleep 2
docker exec -i "$NAME" pg_restore -U postgres -d qualityflow --no-owner --role=qf_owner --exit-on-error < "$B/qualityflow.dump"
if [ -f "$B/mlflow.dump" ]; then docker exec -i "$NAME" pg_restore -U postgres -d mlflow --no-owner --role=mlflow < "$B/mlflow.dump" || true; fi
mkdir -p "$B/.restore-artifacts" && tar -xf "$B/artifacts.tar" -C "$B/.restore-artifacts"
IMAGE=${QF_RESTORE_IMAGE:-qualityflow/python:${QF_IMAGE_TAG:-dev}}
BABS=$(cd "$B" && pwd)
# Uses the image's own code (no source checkout needed). On AWS, artifacts are re-verified from S3.
docker run --rm --network "$NET" -u root -v "$BABS:/restore" \
  -e QF_ENV=test -e QF_ARTIFACT_ROOT="/restore/.restore-artifacts" \
  -e QF_ARTIFACT_BACKEND="${QF_ARTIFACT_BACKEND:-local}" -e QF_ARTIFACT_S3_BUCKET="${QF_ARTIFACT_S3_BUCKET:-}" \
  -e AWS_DEFAULT_REGION="${AWS_DEFAULT_REGION:-us-east-1}" \
  -e QF_DATABASE_URL="postgresql+psycopg://qf_app:qf_app_local@$NAME:5432/qualityflow" \
  -e QF_WORKER_DATABASE_URL="postgresql+psycopg://qf_worker:qf_worker_local@$NAME:5432/qualityflow" \
  -e QF_RESTORE_ADMIN_URL="postgresql+psycopg://postgres:restore@$NAME:5432/qualityflow" \
  -e QF_RESTORE_COUNTS="/restore/counts.csv" -e QF_RESTORE_STARTED="$START" \
  "$IMAGE" python -m demo.restore_check | tee "$B/restore-report.json"
