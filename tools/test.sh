#!/bin/bash
# Run the tests against their own database (emt_test), never the one the apps are using.
set -euo pipefail
cd "$(dirname "$0")/.."
dc() { docker compose --env-file .env.compose "$@"; }
dc up -d db >/dev/null 2>&1
dc exec -T db psql -q -U owner -d emt -c "DROP DATABASE IF EXISTS emt_test WITH (FORCE)" -c "CREATE DATABASE emt_test"
set -a; . ./.env.compose; set +a
ADMIN_URL="postgresql://owner:${DB_OWNER_PASSWORD}@db:5432/emt_test"
API_URL_DB="postgresql://api:${DB_API_PASSWORD}@db:5432/emt_test"
dc run --rm -T --build -e ADMIN_DATABASE_URL="$ADMIN_URL" migrate >/dev/null
dc run --rm -T -e ADMIN_DATABASE_URL="$ADMIN_URL" -e DATABASE_URL="$API_URL_DB" -e API_URL=http://127.0.0.1:8000 api sh -c \
  'uvicorn app.main:app --host 127.0.0.1 --port 8000 --log-level warning & sleep 3; python -m pytest -q -p no:warnings tests/test_pg_layer.py tests/test_ui_config.py tests/test_screens.py tests/test_default_screens.py tests/test_otp.py tests/test_double_submit.py tests/test_limit.py'
