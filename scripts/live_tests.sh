#!/usr/bin/env bash
# Runs live tests in a container next to the running demo. Usage: bash scripts/live_tests.sh <pytest arguments>
set -euo pipefail
cd "$(dirname "$0")/.."
printf 'FROM nl2sql-app\nUSER root\nRUN pip install -q --no-cache-dir pytest==8.*\n' | docker build -q -t nl2sql-test - >/dev/null
exec docker run --rm --network nl2sql_default --add-host host.docker.internal:host-gateway --env-file .env \
  -e APP_DB_HOST=app-db -e SUPERSET_HOST=http://superset:8088 -v "$PWD:/app:ro" nl2sql-test \
  python -m pytest -q -p no:cacheprovider --tb=short "$@"
