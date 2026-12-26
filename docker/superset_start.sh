#!/bin/bash
set -euo pipefail
superset db upgrade
if superset fab list-users 2>/dev/null | grep -q "username:${SUPERSET_ADMIN_USER} "; then
  superset fab reset-password --username "$SUPERSET_ADMIN_USER" --password "$SUPERSET_ADMIN_PASSWORD"
else
  superset fab create-admin --username "$SUPERSET_ADMIN_USER" --firstname NL2SQL --lastname Service \
    --email service@nl2sql.invalid --password "$SUPERSET_ADMIN_PASSWORD"
fi
superset init
exec gunicorn --bind 0.0.0.0:8088 --workers "${SUPERSET_WORKERS:-2}" --worker-class gthread --threads 8 \
  --timeout 120 "superset.app:create_app()"
