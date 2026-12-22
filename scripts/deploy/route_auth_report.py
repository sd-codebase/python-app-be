"""Which routes are public, which need a login. Guards against a deploy silently changing that.

  python scripts/deploy/route_auth_report.py check    # fails if a route in the baseline was removed or now needs more login
  python scripts/deploy/route_auth_report.py update   # accept the current state as the new baseline (review the diff in the PR)
  python scripts/deploy/route_auth_report.py show     # print the current table

Levels: public < optional (login used if sent) < login.
"""
import json
import os
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("auth_baseline.json")
RANK = {"public": 0, "optional": 1, "login": 2}


def current_routes() -> dict:
    os.environ["ENVIRONMENT"] = "production"
    sys.path.insert(0, str(REPO))
    here = Path.cwd()
    with tempfile.TemporaryDirectory() as tmp:  # the app mounts ./resources-data; an empty one is enough here
        os.chdir(tmp)
        os.mkdir("resources-data")
        from app.main import app

        table = {}
        for route in app.routes:
            methods = getattr(route, "methods", None)
            if not methods or not hasattr(route, "dependant"):
                continue
            names = set()

            def walk(dep):
                for sub in dep.dependencies:
                    names.add(getattr(sub.call, "__name__", ""))
                    walk(sub)

            walk(route.dependant)
            level = "login" if names & {"get_current_user", "get_current_active_user"} else "optional" if "get_optional_user" in names else "public"
            for method in sorted(methods - {"HEAD", "OPTIONS"}):
                table[f"{method} {route.path}"] = level
        os.chdir(here)
    return dict(sorted(table.items()))


def compare(old: dict, new: dict):
    removed = [k for k in old if k not in new]
    tightened = [(k, old[k], new[k]) for k in old if k in new and RANK[new[k]] > RANK[old[k]]]
    loosened = [(k, old[k], new[k]) for k in old if k in new and RANK[new[k]] < RANK[old[k]]]
    added = [(k, new[k]) for k in new if k not in old]
    return removed, tightened, loosened, added


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    new = current_routes()
    if mode == "show":
        for k, v in new.items():
            print(f"{v:9} {k}")
        return 0
    if mode == "update":
        BASELINE.write_text(json.dumps(new, indent=1) + "\n")
        print(f"baseline written: {len(new)} routes")
        return 0
    old = json.loads(BASELINE.read_text())
    removed, tightened, loosened, added = compare(old, new)
    for k in removed:
        print(f"REMOVED     {k}  (was {old[k]})")
    for k, a, b in tightened:
        print(f"NEEDS LOGIN {k}  ({a} -> {b})  <- the app may call this before it has a token")
    for k, a, b in loosened:
        print(f"opened up   {k}  ({a} -> {b})")
    for k, v in added:
        print(f"new         {k}  ({v})")
    if removed or tightened:
        print("\nFAIL: routes were removed or now need a login. If that is intended and the apps do not use them, "
              "run `python scripts/deploy/route_auth_report.py update` and commit auth_baseline.json so it is reviewed.")
        return 1
    print("OK: no route removed, none needs more login than before.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
