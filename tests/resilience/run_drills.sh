#!/usr/bin/env bash
# Runs the host-side fault drills. Requires: make dev-streaming && make seed-demo.
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 tests/resilience/drills.py
