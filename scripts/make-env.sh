#!/usr/bin/env bash
# Create .env from .env.example with fresh random secrets. Never overwrites an existing .env.
set -euo pipefail
cd "$(dirname "$0")/.."
if [ -f .env ]; then echo ".env already exists; leaving it unchanged"; exit 0; fi
umask 077
while IFS= read -r line; do
  if [[ "$line" == *"=<generated>" ]]; then
    echo "${line%%=*}=$(openssl rand -hex 24)"
  else
    echo "$line"
  fi
done < .env.example > .env
echo "wrote .env (mode 600) with generated secrets; sign in as admin/engineer/viewer with QF_DEMO_PASSWORD from .env"
