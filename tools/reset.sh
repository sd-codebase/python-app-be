#!/bin/bash
# reset.sh save|restore  - `save` once, then `restore` before each side's web test run.
set -euo pipefail
cd "$(dirname "$0")/.."
dc() { docker compose --env-file .env.compose --profile compare --profile tools "$@"; }
dc run --rm -T -v "$PWD/tools:/srv/tools" -e PYTHONPATH=/srv api python /srv/tools/snapshot.py "$1"
if [ "$1" = restore ]; then
  imp() { dc run --rm -T -e SOURCE_MONGODB_URL=mongodb://refmongo:27017 import python -m app.tools.import_content "$@"; }
  imp --users
  imp --only=predefined_tests,offer_banner
  dc exec -T db psql -q -U owner -d emt -c "DELETE FROM ui_configs" -c "DELETE FROM ui_screens"
  docker restart emt-v2-api-1 >/dev/null   # forget rate-limit counts
fi
if [ "$1" = restore ]; then
  dc run --rm -T -v "$PWD/tools:/srv/tools" -e PYTHONPATH=/srv api python /srv/tools/test_admin.py
fi
