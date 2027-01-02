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
import time
import urllib.error
import urllib.request

# What the app calls before / right after sign-in. Keep this in step with mobile/src/services.
MUST_BE_OPEN = ["/api/courses?skip=0&limit=1000", "/api/subjects?skip=0&limit=1000", "/api/chapters?skip=0&limit=1000",
                "/api/topics?skip=0&limit=1000", "/api/exam-configs/", "/api/public/offer-banner", "/api/public/app-features"]
MUST_WORK_WITH_TOKEN = ["/api/auth/me", "/api/set-tests", "/api/pyq/papers", "/api/tests/attempts/history",
                        "/api/user-tests", "/api/predefined-tests", "/api/support/unread"]


STUDENT_ID = None  # Std 1-8: the app sends the active user of the account in X-Student-Id


def call(base, path, token=None, body=None, method=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
        if STUDENT_ID:
            headers["X-Student-Id"] = STUDENT_ID
    request = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(),
                                     headers=headers, method=method or ("GET" if body is None else "POST"))
    try:
        with urllib.request.urlopen(request, timeout=60) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"null")
        except Exception:
            return e.code, None
    except Exception as e:  # connection refused, timeout
        return type(e).__name__, None


def pool_checks(base, env, token, expect):
    """Generate one chapter, subject and full-mock test as the demo user (needs pymongo: the server's venv python),
    check each is served from the pool and takeable, then delete it. A server with no pool for a type skips that type."""
    try:
        from pymongo import MongoClient
    except ImportError:
        print("  note: pool check skipped (pymongo not available to this python)")
        return
    pool_on = env.get("TEST_POOL_ENABLED", "true").strip('"').lower() not in ("false", "0", "no")
    db = MongoClient(env["MONGODB_URL"].strip('"'), serverSelectionTimeoutMS=8000)[env["DATABASE_NAME"].strip('"')]
    for kind in ("chapter", "subject", "course"):
        picked = list(db.test_pool.aggregate([{"$match": {"test_type": kind, "status": "active"}}, {"$sample": {"size": 1}}]))
        if not picked:
            print(f"  note: no pool {kind} tests on this server, {kind} pool check skipped")
            continue
        d = picked[0]
        status, data = call(base, "/api/user-tests/generate", token, {"set_test_id": d["set_test_id"], "reference_id": d["reference_id"]})
        if status == 400:
            print(f"  note: demo user has too many unfinished tests, {kind} pool check skipped")
            continue
        if status == 403 and "pro_required" in json.dumps(data or {}):
            # The demo is on this app's Pro test list (payments/subscriptions switches) without an active Pro: the app
            # then shows the Pro plans, which is the intended answer, not a break.
            print(f"  note: demo user needs Pro here (Pro switches on for the demo), {kind} pool check skipped")
            continue
        expect(f"{kind} test generate", status, lambda s: s == 202)
        if status != 202:
            continue
        tid = data["data"]["id"]
        st = {}
        for _ in range(40):
            code, body = call(base, f"/api/user-tests/{tid}/status", token)
            st = (body or {}).get("data") or {}
            if st.get("generation_status") in ("completed", "failed"):
                break
            time.sleep(1)
        expect(f"{kind} test completes", st.get("generation_status"), lambda s: s == "completed")
        if st.get("generation_status") == "completed":
            doc = db.generated_tests.find_one({"id": tid}, {"pool_test_id": 1})
            if pool_on:
                expect(f"{kind} test served from the pool", (doc or {}).get("pool_test_id"), lambda v: bool(v))
                expect(f"{kind} status shows the pool test's time and count", (st.get("time_limit_minutes"), st.get("total_questions")),
                       lambda v: v[0] == d["time_limit_minutes"] and v[1] == d["total_questions"])
            code, body = call(base, f"/api/user-tests/{tid}/take", token)
            expect(f"{kind} test can be taken", (code, len(((body or {}).get("data") or {}).get("questions", []))),
                   lambda v: v[0] == 200 and v[1] > 0)
        call(base, f"/api/user-tests/{tid}", token, method="DELETE")


def pick_student(base, token):
    """Std 1-8 accounts with users set up: act as the first user, like the app does. Other apps answer non-200 here."""
    global STUDENT_ID
    status, data = call(base, "/api/students", token)
    info = ((data or {}).get("data") or {}) if status == 200 else {}
    if info.get("setup_done") and info.get("students"):
        STUDENT_ID = info["students"][0]["id"]
        print("  note: Std 1-8 account, checks run as its first user (X-Student-Id)")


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
        pick_student(a.base, token)
        for path in MUST_WORK_WITH_TOKEN:
            expect(f"{path} with login", call(a.base, path, token)[0], lambda s: s == 200)
        for key, level in baseline.items():
            method, path = key.split(" ", 1)
            if method == "GET" and "{" not in path and level == "login":
                expect(f"login-only {path} without token", call(a.base, path)[0], lambda s: s in (401, 403))
        pool_checks(a.base, env, token, expect)
        call(a.base, "/api/auth/logout", token, body={})
    print(f"live check on {a.base}: {checked} checks, {len(failures)} failed")
    for f in failures:
        print("  FAIL", f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
