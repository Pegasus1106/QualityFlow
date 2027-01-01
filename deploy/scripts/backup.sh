#!/usr/bin/env bash
# Consistent logical backup: app DB + MLflow DB (pg_dump custom format) + artifact tarball + manifest.
# Usage: deploy/scripts/backup.sh [compose args...]   Optional: QF_BACKUP_S3_URI=s3://bucket/prefix
set -euo pipefail
COMPOSE=${COMPOSE:-"docker compose -f deploy/compose/compose.yaml"}
TS=$(date -u +%Y%m%dT%H%M%SZ)
OUT=${QF_BACKUP_DIR:-backups}/$TS
mkdir -p "$OUT"
echo "backup -> $OUT"
$COMPOSE exec -T postgres pg_dump -U postgres -d qualityflow -Fc --no-owner > "$OUT/qualityflow.dump"
HAS_MLFLOW=$($COMPOSE exec -T postgres psql -U postgres -tAc "SELECT 1 FROM pg_database WHERE datname='mlflow'")
if [ "$HAS_MLFLOW" = "1" ]; then
  $COMPOSE exec -T postgres pg_dump -U postgres -d mlflow -Fc --no-owner > "$OUT/mlflow.dump"
fi
$COMPOSE exec -T api sh -c 'cd /data/artifacts && tar -cf - .' > "$OUT/artifacts.tar"
$COMPOSE exec -T postgres psql -U postgres -d qualityflow -tA -F, -c \
  "SELECT 'tenants', count(*) FROM tenants UNION ALL SELECT 'ingest_events', count(*) FROM ingest_events
   UNION ALL SELECT 'predictions', count(*) FROM predictions UNION ALL SELECT 'release_policies', count(*) FROM release_policies
   UNION ALL SELECT 'audit_events', count(*) FROM audit_events UNION ALL SELECT 'model_versions', count(*) FROM model_versions" \
  > "$OUT/counts.csv"
SHA=$(command -v sha256sum || echo "shasum -a 256")
( cd "$OUT" && $SHA *.dump artifacts.tar counts.csv > SHA256SUMS )
cat > "$OUT/manifest.json" <<JSON
{"created_at": "$TS", "code_version": "$(git rev-parse --short=12 HEAD 2>/dev/null || echo unknown)",
 "files": "SHA256SUMS", "note": "Logical dumps are transactionally consistent per database. Kafka is not backed up; resume from outbox/DB state."}
JSON
if [ -n "${QF_BACKUP_S3_URI:-}" ]; then
  aws s3 cp --recursive --sse AES256 "$OUT" "$QF_BACKUP_S3_URI/$TS/"
fi
echo "backup complete: $OUT"; cat "$OUT/counts.csv"
