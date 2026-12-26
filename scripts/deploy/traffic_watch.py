"""Looks at what real apps got from the server since a moment (nginx log). Run on the server.

  python3 traffic_watch.py --since <unix seconds> --baseline auth_baseline.json [--log /var/log/nginx/access.log]

Fails (exit 1) when an app (okhttp / iOS CFNetwork) got:
  - any 5xx on /api,
  - 401/403 on a route the baseline says is public (the exact mistake that broke the apps once),
  - 404 on /api (the app calling something that no longer exists).
The nginx log is shared by all backends, so this watches every app, not only the one just deployed.
"""
import argparse
import json
import re
import sys
from datetime import datetime

LINE = re.compile(r'^(\S+) \S+ \S+ \[([^\]]+)\] "(\S+) (\S+)[^"]*" (\d{3}) \S+ "[^"]*" "([^"]*)"')


def template_regex(path):
    return re.compile("^" + re.sub(r"\\\{[^}]+\\\}", "[^/]+", re.escape(path.rstrip("/"))) + "/?$")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--since", type=float, required=True)
    p.add_argument("--baseline", required=True)
    p.add_argument("--log", default="/var/log/nginx/access.log")
    a = p.parse_args()
    public = {}
    for key, level in json.load(open(a.baseline)).items():
        method, path = key.split(" ", 1)
        if level == "public":
            public.setdefault(method, []).append(template_regex(path))
    seen, problems = 0, {}
    for line in open(a.log, errors="replace"):
        m = LINE.match(line)
        if not m:
            continue
        ip, when, method, target, status, agent = m.groups()
        if not (agent.startswith("okhttp") or "CFNetwork" in agent):
            continue
        if datetime.strptime(when, "%d/%b/%Y:%H:%M:%S %z").timestamp() < a.since:
            continue
        path = target.split("?")[0]
        if not path.startswith("/api/"):
            continue
        seen += 1
        status = int(status)
        why = None
        if status >= 500:
            why = "server error"
        elif status in (401, 403) and any(r.match(path) for r in public.get(method, [])):
            why = "refused a route that is meant to be public"
        elif status == 404 and path.startswith("/api/verify/"):
            why = None  # QVerify answers 404 on purpose where it is switched off
        elif status == 404 and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}", path):
            why = "app asked for something that does not exist"
        if why:
            key = (why, method, re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "ID", path), status)
            problems[key] = problems.get(key, 0) + 1
    print(f"traffic watch: {seen} app requests since the deploy, {sum(problems.values())} problems")
    for (why, method, path, status), n in sorted(problems.items(), key=lambda kv: -kv[1]):
        print(f"  PROBLEM x{n}: {method} {path} -> {status} ({why})")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
