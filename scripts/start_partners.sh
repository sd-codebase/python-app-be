#!/bin/bash
# Partners service on this computer: API on :8071 (settings in .env.partners.local at the repo root).
#   scripts/start_partners.sh            # local Mongo from PARTNERS_MONGODB_URL, OTP printed here
#   PARTNERS_PORT=8072 scripts/start_partners.sh
set -u
BE="$(cd "$(dirname "$0")/.." && pwd)"
PY="${PARTNERS_PYTHON:-$BE/venv/bin/python}"
[ -x "$PY" ] || PY="$BE/../../code/jee-neet-adv-mock-tests/be/venv/bin/python"
[ -f "$BE/.env.partners.local" ] || echo "note: $BE/.env.partners.local not found; using defaults (local Mongo, development OTP)"
cd "$BE" && exec "$PY" -m uvicorn app.partners_main:app --host 127.0.0.1 --port "${PARTNERS_PORT:-8071}" ${PARTNERS_RELOAD:-}
