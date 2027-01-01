#!/usr/bin/env bash
# ONE hourly cron job for ALL app backends: runs each backend's scripts/hourly_store_check.py (with that app's own .env),
# one app after the other, never in parallel (VPS load). A backend that doesn't have the script yet is skipped.
# Cron (root):  7 * * * *  bash /var/www/apps/neet-backend/scripts/hourly_store_check_all.sh >> /var/log/store-check.log 2>&1
set -u
APPS_DIR="${APPS_DIR:-/var/www/apps}"
BACKENDS="python-app-be neet-backend jeeadvanced-backend mpscgs-backend mhtcetpcm-backend mhtcetpcb-backend policebharti-backend scholarship4-backend scholarship7-backend school18-backend"
LOCK=/tmp/hourly_store_check_all.lock
exec 9>"$LOCK"
if ! flock -n 9; then echo "$(date -u +%FT%TZ) previous run still going, skipping"; exit 0; fi
for b in $BACKENDS; do
  d="$APPS_DIR/$b"
  if [ ! -f "$d/scripts/hourly_store_check.py" ]; then echo "$(date -u +%FT%TZ) $b: no script yet, skipped"; continue; fi
  out=$(cd "$d" && timeout 300 venv/bin/python scripts/hourly_store_check.py 2>&1 | tail -1)
  echo "$(date -u +%FT%TZ) $b: $out"
  sleep 5
done
