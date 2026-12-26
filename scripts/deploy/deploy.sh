#!/bin/bash
# Deploy Develop to the backends with checks and automatic rollback. Run from the Mac, from the be repo.
#   scripts/deploy/deploy.sh plan                  route gate + what would change on each server (changes nothing)
#   scripts/deploy/deploy.sh check [app ...]       app-style check of the servers as they are now (changes nothing)
#   scripts/deploy/deploy.sh prepare <app> ...     save a server's hand edits under /root/hand-edits-<date>/ and clean them (a deploy refuses a server that has any)
#   scripts/deploy/deploy.sh deploy <app> [app...] deploy one at a time; stops and rolls back at the first failure
# Watch time after each server: WATCH=120 (seconds, 0 = skip the traffic watch).
set -u
HOST=root@189.72.146.80
# pm2 name : dir under /var/www/apps : port : nginx site (its own log /var/log/nginx/<site>.access.log)
APPS="jeeadvanced-backend:jeeadvanced-backend:8052:jeeadvanced mpscgs-backend:mpscgs-backend:8053:mpscgs mhtcetpcm-backend:mhtcetpcm-backend:8054:mhtcetpcm mhtcetpcb-backend:mhtcetpcb-backend:8055:mhtcetpcb policebharti-backend:policebharti-backend:8056:policebharti neet-backend:neet-backend:8051:neet jeemains-backend:python-app-be:8050:jeemain scholarship4-backend:scholarship4-backend:8057:scholarship4 scholarship7-backend:scholarship7-backend:8058:scholarship7 school18-backend:school18-backend:8059:school18"
here=$(cd "$(dirname "$0")" && pwd); repo=$(cd "$here/../.." && pwd)
# a Python that has the app's packages (FastAPI): PYTHON=... wins, else the venv of this checkout or of the main be checkout
PY=${PYTHON:-}
for c in "$repo/venv/bin/python" "$repo/../../be/venv/bin/python" "$repo/../be/venv/bin/python"; do [ -z "$PY" ] && [ -x "$c" ] && PY=$c; done
PY=${PY:-python3}
mode=${1:-plan}; shift || true
want="$*"

gate() {
  echo "== route gate (against the committed baseline)"
  "$PY" -W ignore "$repo/scripts/deploy/route_auth_report.py" check 2>&1
}
ship_kit() {
  ssh -o BatchMode=yes $HOST 'rm -rf /tmp/deploy-gate; mkdir -p /tmp/deploy-gate'
  scp -q -o BatchMode=yes "$here/live_check.py" "$here/traffic_watch.py" "$here/remote_deploy.sh" "$here/auth_baseline.json" $HOST:/tmp/deploy-gate/
}
selected() { for a in $APPS; do n=${a%%:*}; if [ -z "$want" ] || [[ " $want " == *" $n "* ]] || [[ " $want " == *" ${n%-backend} "* ]]; then echo $a; fi; done; }

case $mode in
  plan)
    gate; rc=$?
    echo "== servers"; ssh -o BatchMode=yes $HOST 'for d in /var/www/apps/*-backend /var/www/apps/python-app-be; do [ -d $d/.git ] && { cd $d; git fetch -q origin; echo "$(basename $d): at $(git rev-parse --short HEAD), behind Develop by $(git rev-list --count HEAD..origin/Develop), local edits to tracked files: $(git status --porcelain --untracked-files=no | wc -l) changed tracked files, $(git ls-files --others --exclude-standard -- app | grep -vc __pycache__) extra files in app/"; }; done'
    exit $rc ;;
  check)
    ship_kit; fail=0
    for a in $(selected); do IFS=: read name dir port site <<<"$a"; echo "== $name"; ssh -o BatchMode=yes $HOST "bash /tmp/deploy-gate/remote_deploy.sh $name $dir $port 0 --check-only" || fail=1; done
    ssh -o BatchMode=yes $HOST 'rm -rf /tmp/deploy-gate'; exit $fail ;;
  prepare)
    [ -z "$want" ] && { echo "name the app(s) to prepare, e.g.: deploy.sh prepare scholarship4-backend"; exit 2; }
    ship_kit
    for a in $(selected); do IFS=: read name dir port site <<<"$a"; ssh -o BatchMode=yes $HOST "bash /tmp/deploy-gate/remote_deploy.sh $name $dir $port 0 --prepare" || { ssh -o BatchMode=yes $HOST 'rm -rf /tmp/deploy-gate'; exit 1; }; done
    ssh -o BatchMode=yes $HOST 'rm -rf /tmp/deploy-gate' ;;
  deploy)
    [ -z "$want" ] && { echo "name the app(s) to deploy, e.g.: deploy.sh deploy neet-backend"; exit 2; }
    gate || { echo "Route gate failed: not deploying."; exit 1; }
    git -C "$repo" fetch -q origin; [ "$(git -C "$repo" rev-parse HEAD)" = "$(git -C "$repo" rev-parse origin/Develop)" ] || { echo "This checkout is not at origin/Develop: not deploying."; exit 1; }
    ship_kit
    for a in $(selected); do
      IFS=: read name dir port site <<<"$a"; echo "== $name"
      ssh -o BatchMode=yes $HOST "bash /tmp/deploy-gate/remote_deploy.sh $name $dir $port ${WATCH:-120} \"\" $site" || { echo "STOPPED at $name; later servers untouched."; ssh -o BatchMode=yes $HOST 'rm -rf /tmp/deploy-gate'; exit 1; }
    done
    ssh -o BatchMode=yes $HOST 'rm -rf /tmp/deploy-gate'; echo "all done" ;;
  *) echo "usage: deploy.sh plan | check [app...] | prepare <app>... | deploy <app>..."; exit 2 ;;
esac
