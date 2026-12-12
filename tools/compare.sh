#!/bin/bash
# Compare the current Develop backend with this one. Needs emt-dev-mongo running.
set -euo pipefail
cd "$(dirname "$0")/.."
dc() { docker compose --env-file .env.compose --profile compare --profile tools "$@"; }
mkdir -p tools/out
dc up -d db refmongo
if ! docker exec emt-v2-refmongo-1 mongosh --quiet --eval 'quit(db.getSiblingDB("neet").questions.estimatedDocumentCount() > 0 ? 0 : 1)'; then
  docker exec emt-dev-mongo mongodump --quiet --archive | docker exec -i emt-v2-refmongo-1 mongorestore --quiet --archive
fi
dc up -d oldapi api
dc run --rm api python /srv/tools/compare.py seed
dc run --rm -e SOURCE_MONGODB_URL=mongodb://refmongo:27017 import python -m app.tools.import_content --only=predefined_tests,offer_banner
dc run --rm -e SOURCE_MONGODB_URL=mongodb://refmongo:27017 import python -m app.tools.import_content --users
dc run --rm api python /srv/tools/compare.py verify
