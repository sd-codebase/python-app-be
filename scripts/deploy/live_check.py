"""Checks one running backend the way the mobile app uses it. Plain Python, no packages.

  python3 live_check.py --base http://127.0.0.1:8051 --env /var/www/apps/neet-backend/.env --baseline auth_baseline.json

1. Routes that must stay open answer without a login (the app asks for these before it has a token).
2. Every public route without parameters is not refused (no 401/403/5xx).
3. Demo sign-in works, and the login-only routes the app uses answer with the token.
4. Login-only routes still refuse a request without a token.
Exit code 1 if anything failed.
"""
import argparse
import json
import sys
import urllib.error
import urllib.request

# What the app calls before / right after sign-in. Keep this in step with mobile/src/services.
MUST_BE_OPEN = ["/api/courses?skip=0&limit=1000", "/api/subjects?skip=0&limit=1000", "/api/chapters?skip=0&limit=1000",
                "/api/topics?skip=0&limit=1000", "/api/exam-configs/", "/api/public/offer-banner", "/api/public/app-features"]
MUST_WORK_WITH_TOKEN = ["/api/auth/me", "/api/set-tests", "/api/pyq/papers", "/api/tests/attempts/history",
                        "/api/user-tests", "/api/predefined-tests", "/api/support/unread"]


def call(base, path, token=None, body=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers, method="GET" if body is None else "POST")
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception as e:  # connection refused, timeout
        return type(e).__name__, None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True)
    p.add_argument("--env", required=True)
    p.add_argument("--baseline", required=True)
    a = p.parse_args()
    env = dict(l.strip().split("=", 1) for l in open(a.env) if "=" in l and not l.startswith("#"))
    baseline = json.load(open(a.baseline))
    failures, checked = [], 0

    def expect(label, got, ok):
        nonlocal checked
        checked += 1
        if not ok(got):
            failures.append(f"{label} -> {got}")

    status, _ = call(a.base, "/health")
    expect("GET /health", status, lambda s: s == 200)
    for path in MUST_BE_OPEN:
        expect(f"{path} without login (app needs this open)", call(a.base, path)[0], lambda s: s == 200)
    for key, level in baseline.items():
        method, path = key.split(" ", 1)
        if method != "GET" or "{" in path or level != "public":
            continue
        expect(f"public {path} without login", call(a.base, path)[0], lambda s: isinstance(s, int) and s not in (401, 403) and s < 500)

    status, data = call(a.base, "/api/auth/verify-whatsapp-otp",
                        body={"phone": env["DEMO_WHATSAPP_NUMBER"].strip('"'), "otp": env["DEMO_OTP"].strip('"')})
    token = ((data or {}).get("data") or {}).get("access_token") if status == 200 else None
    expect("demo sign-in", status, lambda s: s == 200 and token)
    if token:
        for path in MUST_WORK_WITH_TOKEN:
            expect(f"{path} with login", call(a.base, path, token)[0], lambda s: s == 200)
        for key, level in baseline.items():
            method, path = key.split(" ", 1)
            if method == "GET" and "{" not in path and level == "login":
                expect(f"login-only {path} without token", call(a.base, path)[0], lambda s: s in (401, 403))
        call(a.base, "/api/auth/logout", token, body={})
    print(f"live check on {a.base}: {checked} checks, {len(failures)} failed")
    for f in failures:
        print("  FAIL", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
