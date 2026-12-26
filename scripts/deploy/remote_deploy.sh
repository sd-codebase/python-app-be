#!/bin/bash
# Runs ON the server. Deploys one backend, checks it, rolls back by itself when a check fails.
#   remote_deploy.sh <pm2 name> <dir> <port> <watch seconds> [--check-only|--prepare] [site]
# site = the nginx site name; the traffic watch reads /var/log/nginx/<site>.access.log + web.access.log (the web app
# also calls this backend), and counts only requests this backend served.
name=$1; dir=/var/www/apps/$2; port=$3; watch=${4:-120}; mode=$5; site=$6
kit=/tmp/deploy-gate; cd "$dir" || exit 2
old=$(git rev-parse HEAD)
# a "hand edit" = a changed tracked file, or a file inside app/ that git does not know (e.g. a route copied over by hand)
hand_edits() { git status --porcelain --untracked-files=all -- app | grep -v '__pycache__'; git status --porcelain --untracked-files=no | grep -v '^.. app/'; }
wait_healthy() { for i in $(seq 1 60); do [ "$(curl -s -o /dev/null -w '%{http_code}' 127.0.0.1:$port/health)" = 200 ] && return 0; sleep 1; done; return 1; }
py=python3; [ -x $dir/venv/bin/python ] && py=$dir/venv/bin/python   # the app's venv has pymongo (the pool check reads the database)
checks() {
  $py $kit/live_check.py --base http://127.0.0.1:$port --env $dir/.env --baseline $kit/auth_baseline.json || return 1
  [ "$watch" -gt 0 ] && { sleep "$watch"; python3 $kit/traffic_watch.py --since "$1" --baseline $kit/auth_baseline.json --port $port --log /var/log/nginx/$site.access.log --log /var/log/nginx/web.access.log || return 1; }
  return 0
}
rollback() { echo "ROLLBACK $name to $old"; git reset -q --hard "$old"; pm2 restart "$name" --update-env >/dev/null; wait_healthy && echo "rolled back, healthy" || echo "ROLLED BACK BUT NOT HEALTHY - look now"; }

if [ "$mode" = "--check-only" ]; then $py $kit/live_check.py --base http://127.0.0.1:$port --env $dir/.env --baseline $kit/auth_baseline.json; exit $?; fi
if [ "$mode" = "--prepare" ]; then
  edits=$(hand_edits); [ -z "$edits" ] && { echo "$name: no hand edits, nothing to prepare"; exit 0; }
  save=/root/hand-edits-$(date +%F)/$name; mkdir -p "$save"; git diff -- . > "$save/tracked-edits.patch"
  git ls-files --others --exclude-standard -- app | grep -v __pycache__ | while read -r f; do mkdir -p "$save/$(dirname "$f")"; cp "$f" "$save/$f"; done
  echo "$name: saved to $save:"; echo "$edits" | sed 's/^/    /'
  git checkout -q -- . && git ls-files --others --exclude-standard -- app | grep -v __pycache__ | xargs -r rm -f
  [ -z "$(hand_edits)" ] && echo "$name: clean now" || { echo "$name: STILL has edits"; exit 2; }
  exit 0
fi
if [ "$watch" -gt 0 ] && { [ -z "$site" ] || [ ! -f /var/log/nginx/$site.access.log ]; }; then echo "STOP: no per-site nginx log for $name (/var/log/nginx/$site.access.log); not deploying"; exit 2; fi
if [ -n "$(hand_edits)" ]; then echo "STOP: $name has hand edits (changed or extra files in app/). Look at them, then run: deploy.sh prepare <app>  (saves them, then cleans):"; hand_edits | sed 's/^/    /'; exit 2; fi
git fetch -q origin && git pull -q --ff-only origin Develop || { echo "STOP: cannot fast-forward $name"; exit 2; }
new=$(git rev-parse HEAD); echo "$name: $old -> $new"
[ "$old" = "$new" ] && { echo "already up to date"; exit 0; }
start=$(date +%s); pm2 restart "$name" --update-env >/dev/null
wait_healthy || { echo "$name did not become healthy"; rollback; exit 1; }
checks "$start" || { rollback; exit 1; }
echo "$name OK at $new"
