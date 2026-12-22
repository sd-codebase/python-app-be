#!/bin/bash
# Admin dashboard on this computer: SSH tunnel (reconnects itself), admin API :8070, pages :3051.
#   scripts/start_admin.sh [path-to-ui-folder]
set -u
BE="$(cd "$(dirname "$0")/.." && pwd)"
UI="${1:-$BE/../admin-ui}"
PY="${ADMIN_PYTHON:-$BE/venv/bin/python}"
[ -x "$PY" ] || PY="$BE/../../be/venv/bin/python"

tunnel() {
  while true; do
    ssh -N -o BatchMode=yes -o ExitOnForwardFailure=yes -o ServerAliveInterval=30 -o ServerAliveCountMax=3 \
      -L 27018:127.0.0.1:27017 root@189.72.146.80
    echo "tunnel closed; reconnecting in 5 seconds"
    sleep 5
  done
}
tunnel & TUNNEL=$!
(cd "$BE" && exec "$PY" -m uvicorn app.admin_main:app --host 127.0.0.1 --port 8070) & API=$!
trap 'pkill -P $TUNNEL; kill $TUNNEL $API 2>/dev/null' EXIT INT TERM
cd "$UI" && npx vite --port 3051 --strictPort --host localhost ${ADMIN_OPEN---open /hub.html}
