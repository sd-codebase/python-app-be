"""Old backend (MongoDB) against new backend (PostgreSQL), for every app.

  1. `seed`    create realistic activity on the old backend
  2. import users into PostgreSQL (app.tools.import_content --users)
  3. `verify`  the same requests, with the old backend's tokens, must give identical answers,
               and the same submissions must be graded identically

Runs inside the compose network (see tools/compare.sh). Writes state to /srv/tools/out.
"""
import json
import sys
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime

import bcrypt
from pymongo import MongoClient

APPS = ["jee-mains", "neet", "jee-advanced", "mht-cet-pcm", "mht-cet-pcb", "mpsc-gs", "police-bharti"]
OLD = {app: f"http://oldapi:{9001 + i}" for i, app in enumerate(APPS)}
NEW = "http://api:8000"
ADMIN_EMAIL, ADMIN_PASSWORD = "compare-admin@example.com", "compare-only-password"
STUDENT, SECOND = "9999999999", "9999999999"
STATE = "/srv/tools/out/state.json"
problems: list = []
checks = 0


def call(base, app, method, path, body=None, token=None):
    req = urllib.request.Request(base + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None)
    req.add_header("Content-Type", "application/json")
    if base == NEW:
        req.add_header("X-App-Key", app)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=300) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, raw.decode(errors="replace")[:200]


def wait(base):
    for _ in range(180):
        try:
            urllib.request.urlopen(base + "/health", timeout=2)
            return
        except Exception:
            time.sleep(1)
    raise SystemExit(f"{base} did not start")


def ok(result, what):
    status, body = result
    if status >= 300:
        problems.append(f"setup {what}: {status} {str(body)[:200]}")
        return None
    return body.get("data") if isinstance(body, dict) else body


def student_token(base, app):
    ok(call(base, app, "POST", "/api/auth/send-whatsapp-otp", {"phone": STUDENT}), app + " otp")
    data = ok(call(base, app, "POST", "/api/auth/verify-whatsapp-otp", {"phone": STUDENT, "otp": "123456"}), app + " verify")
    if data.get("is_new_user"):
        data = ok(call(base, app, "POST", "/api/auth/complete-registration",
                       {"phone": STUDENT, "full_name": "Compare Student"}), app + " register")
    return data["access_token"]


def answer_for(i, qid, option_style):
    """A spread of right, wrong and blank answers, the same for both backends."""
    if i % 5 == 4:
        return {"question_id": qid, "user_answer": None}
    return {"question_id": qid, "user_answer": option_style[i % 4]}


def options_of(app):
    return "1234" if app in ("mpsc-gs", "police-bharti") else "abcd"


def generate(base, app, token, pattern, ref):
    data = ok(call(base, app, "POST", "/api/user-tests/generate",
                   {"set_test_id": pattern["id"], "reference_id": ref}, token), f"{app} generate {pattern['test_type']}")
    if not data:
        return None
    for _ in range(600):
        status = ok(call(base, app, "GET", f"/api/user-tests/{data['id']}/status", token=token), app + " status")
        if status["generation_status"] in ("completed", "failed"):
            break
        time.sleep(0.2)
    if status["generation_status"] != "completed":
        problems.append(f"{app} generation failed: {status.get('error_message')}")
        return None
    return ok(call(base, app, "GET", f"/api/user-tests/{data['id']}", token=token), app + " test")


def references(app, token, base):
    course = ok(call(base, app, "GET", "/api/courses/", token=token), app + " courses")[0]
    subject = ok(call(base, app, "GET", f"/api/subjects/?course_id={course['id']}", token=token), app + " subjects")[0]
    chapter = ok(call(base, app, "GET", f"/api/chapters/?subject_id={subject['id']}", token=token), app + " chapters")[0]
    topic = ok(call(base, app, "GET", f"/api/topics/?chapter_id={chapter['id']}", token=token), app + " topics")[0]
    return {"course": course["id"], "subject": subject["id"], "chapter": chapter["id"], "topic": topic["id"]}


def seed():
    mongo = MongoClient("mongodb://refmongo:27017")
    state = {}
    for app in APPS:
        base, db = OLD[app], mongo[app]
        wait(base)
        for name in ("users", "generated_tests", "test_attempts", "predefined_test_attempts", "pyq_attempts",
                     "dpp_attempts", "question_reports", "support_tickets", "support_limits",
                     "activity_logs", "activity_devices", "blacklisted_tokens"):
            db[name].delete_many({})
        db.users.insert_one({
            "id": str(uuid.uuid4()), "full_name": "Compare Admin", "email": ADMIN_EMAIL, "role": "admin",
            "password_hash": bcrypt.hashpw(ADMIN_PASSWORD.encode(), bcrypt.gensalt()).decode(),
            "is_active": True, "is_verified": True, "created_at": datetime.now(), "updated_at": datetime.now()})

        token = student_token(base, app)
        admin = ok(call(base, app, "POST", "/api/auth/login",
                        {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}), app + " admin login")["access_token"]
        refs = references(app, token, base)
        patterns = ok(call(base, app, "GET", "/api/set-tests", token=token), app + " set-tests")
        styles = options_of(app)
        generated, unsubmitted = [], []
        by_type = {}
        for p in patterns:
            by_type.setdefault(p["test_type"], p)
        for kind, pattern in by_type.items():
            test = generate(base, app, token, pattern, refs[kind])
            if not test:
                continue
            answers = [answer_for(i, q["question_id"], styles) for i, q in enumerate(test["questions"])]
            ok(call(base, app, "POST", "/api/tests/submit", {
                "test_id": test["id"], "test_source": "user_generated", "answers": answers,
                "time_taken_seconds": 120}, token), f"{app} submit {kind}")
            generated.append(test["id"])
        # left unsubmitted: graded later on both sides
        for kind in ("chapter", "subject"):
            if kind in by_type:
                test = generate(base, app, token, by_type[kind], refs[kind])
                if test:
                    unsubmitted.append({"id": test["id"], "questions": [q["question_id"] for q in test["questions"]]})

        predefined = None
        if "chapter" in by_type:
            made = ok(call(base, app, "POST", "/api/admin/predefined-tests",
                           {"set_test_id": by_type["chapter"]["id"], "reference_id": refs["chapter"]}, admin), app + " predefined")
            if made:
                for _ in range(300):
                    now = ok(call(base, app, "GET", f"/api/admin/predefined-tests/{made['id']}", token=admin), app + " pt")
                    if now["status"] not in ("pending", "in_progress"):
                        break
                    time.sleep(0.2)
                predefined = made["id"]

        pyq = {}
        papers = ok(call(base, app, "GET", "/api/pyq/papers", token=token), app + " papers") or {}
        papers = papers.get("papers") or papers.get("items") or [] if isinstance(papers, dict) else papers
        for index, paper in enumerate(papers[:2]):
            start = ok(call(base, app, "POST", f"/api/pyq/papers/{paper['slug']}/start", {}, token), app + " pyq start")
            if not start:
                continue
            aid = start.get("attempt_id") or start.get("id")
            attempt = ok(call(base, app, "GET", f"/api/pyq/attempts/{aid}", token=token), app + " pyq get")
            answers = [{"question_id": q["question_id"], "answer": styles[i % 4], "time_sec": 3}
                       for i, q in enumerate(attempt["questions"][:30])]
            ok(call(base, app, "PUT", f"/api/pyq/attempts/{aid}/save",
                    {"answers": answers, "time_spent_sec": 90}, token), app + " pyq save")
            if index == 0:
                ok(call(base, app, "POST", f"/api/pyq/attempts/{aid}/submit",
                        {"answers": answers, "time_spent_sec": 100}, token), app + " pyq submit")
                pyq["submitted"] = aid
            else:
                pyq["open"] = aid
            pyq[f"slug{index}"] = paper["slug"]

        dpp = {}
        today = ok(call(base, app, "GET", "/api/dpp/today", token=token), app + " dpp") or {}
        for index, item in enumerate((today.get("sets") or [])[:2]):
            start = ok(call(base, app, "POST", f"/api/dpp/sets/{item['subject_key']}/start", {}, token), app + " dpp start")
            if not start:
                continue
            aid = start.get("attempt_id") or start.get("id")
            attempt = ok(call(base, app, "GET", f"/api/dpp/attempts/{aid}", token=token), app + " dpp get")
            answers = [{"question_id": q["question_id"], "answer": styles[i % 4]} for i, q in enumerate(attempt["questions"][:6])]
            path = "submit" if index == 0 else "save"
            ok(call(base, app, "POST" if index == 0 else "PUT", f"/api/dpp/attempts/{aid}/{path}",
                    {"answers": answers, "time_spent_sec": 60}, token), app + " dpp " + path)
            dpp["submitted" if index == 0 else "open"] = aid

        history = ok(call(base, app, "GET", "/api/tests/attempts/history", token=token), app + " history")
        items = history if isinstance(history, list) else history.get("items") or history.get("attempts") or []
        report = None
        if items:
            detail = ok(call(base, app, "GET", f"/api/tests/attempts/{items[0]['attempt_id']}", token=token), app + " detail")
            qid = detail["results"][0]["question_id"]
            report = ok(call(base, app, "POST", "/api/question-reports",
                             {"question_id": qid, "attempt_id": items[0]["attempt_id"], "reason": "wrong_answer",
                              "comment": "compare"}, token), app + " report")
        ticket = ok(call(base, app, "POST", "/api/support/tickets", {
            "subject": "Compare", "message": "Compare message", "platform": "android", "app": app, "app_version": "1.3.0"}, token), app + " ticket")
        if ticket:
            ok(call(base, app, "POST", f"/api/admin/support/tickets/{ticket['id']}/reply", {"message": "Reply"}, admin), app + " reply")
        ok(call(base, app, "POST", "/api/activity-logs/batch", {
            "device_id": "dev-compare", "device": {"platform": "android", "app_variant": app},
            "events": [{"event_id": f"{app}-{i}", "name": "screen_view", "category": "screen",
                        "ts": f"2026-12-12T10:00:0{i}Z", "session_id": "s1", "seq": i, "screen": "Home"} for i in range(5)]},
            token), app + " activity")
        ok(call(base, app, "PUT", "/api/admin/offer-banner", {"enabled": True, "content": None}, admin), app + " banner")

        state[app] = {"token": token, "admin": admin, "refs": refs, "generated": generated,
                      "unsubmitted": unsubmitted, "predefined": predefined, "pyq": pyq, "dpp": dpp,
                      "ticket": ticket and ticket["id"], "papers": [p["slug"] for p in papers[:3]],
                      "attempts": [i["attempt_id"] for i in items[:6]]}
        print("seeded", app, flush=True)
    with open(STATE, "w") as f:
        json.dump(state, f)


# Values that legitimately depend on the moment of the request
VOLATILE = {"remaining_seconds", "seconds_left", "time_left_seconds", "server_time"}
WRITE_TIME = VOLATILE | {"id", "attempt_id", "created_at", "updated_at", "submitted_at", "started_at"}


def strip(value, keys):
    if isinstance(value, dict):
        return {k: strip(v, keys) for k, v in value.items() if k not in keys}
    if isinstance(value, list):
        return [strip(v, keys) for v in value]
    return value


def first_difference(a, b, path="$"):
    if type(a) is not type(b):
        return f"{path}: {str(a)[:80]!r} != {str(b)[:80]!r}"
    if isinstance(a, dict):
        for k in list(a) + [k for k in b if k not in a]:
            if k not in a or k not in b:
                return f"{path}.{k}: only in {'old' if k in a else 'new'}"
            d = first_difference(a[k], b[k], f"{path}.{k}")
            if d:
                return d
    elif isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: length {len(a)} != {len(b)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = first_difference(x, y, f"{path}[{i}]")
            if d:
                return d
    elif a != b:
        return f"{path}: {str(a)[:80]!r} != {str(b)[:80]!r}"
    return None


def same(app, method, path, token, body=None, ignore=VOLATILE):
    global checks
    checks += 1
    old = call(OLD[app], app, method, path, body, token)
    new = call(NEW, app, method, path, body, token)
    if old[0] != new[0]:
        problems.append(f"{app} {method} {path}: status {old[0]} != {new[0]} {str(new[1])[:200]}")
        return
    a, b = strip(old[1], ignore), strip(new[1], ignore)
    if path.startswith("/api/admin/predefined-tests") and isinstance(a.get("data"), list):
        # many seeded tests share one timestamp; neither database promises an order among ties
        for side in (a, b):
            side["data"] = sorted(side["data"], key=lambda t: str(t.get("id")))
    diff = first_difference(a, b)
    if diff:
        problems.append(f"{app} {method} {path}: {diff}")


def verify():
    with open(STATE) as f:
        state = json.load(f)
    wait(NEW)
    for app in APPS:
        wait(OLD[app])
        s, refs = state[app], state[app]["refs"]
        t, a = s["token"], s["admin"]
        gets = ["/api/auth/me", "/api/courses/", "/api/subjects/", f"/api/subjects/?course_id={refs['course']}",
                f"/api/chapters/?subject_id={refs['subject']}", f"/api/topics/?chapter_id={refs['chapter']}",
                f"/api/courses/{refs['course']}", f"/api/topics/{refs['topic']}",
                "/api/set-tests", "/api/user-tests", "/api/tests/attempts/history",
                "/api/pyq/papers", "/api/pyq/attempts", "/api/dpp/today", "/api/dpp/attempts", "/api/dpp/streak",
                "/api/support/tickets", "/api/support/unread", "/api/question-reports/mine",
                "/api/public/offer-banner", "/api/global-notifications?apiVersion=1.3.0", "/api/exam-configs/",
                f"/api/predefined-tests/by-reference/{refs['chapter']}",
                f"/api/predefined-tests/by-reference/chapter/{refs['chapter']}",
                f"/api/user-tests/by-reference/chapter/{refs['chapter']}"]
        gets += [f"/api/user-tests/{i}" for i in s["generated"] + [u["id"] for u in s["unsubmitted"]]]
        gets += [f"/api/tests/attempts/{i}" for i in s["attempts"]]
        gets += [f"/api/pyq/papers/{slug}" for slug in s["papers"]]
        gets += [f"/api/pyq/attempts/{i}" for i in s["pyq"].values() if len(i) == 36]
        if s["pyq"].get("submitted"):
            gets.append(f"/api/pyq/attempts/{s['pyq']['submitted']}/review")
        gets += [f"/api/dpp/attempts/{i}" for i in s["dpp"].values()]
        if s["dpp"].get("submitted"):
            gets.append(f"/api/dpp/attempts/{s['dpp']['submitted']}/review")
        if s["predefined"]:
            gets.append(f"/api/predefined-tests/{s['predefined']}")
        for path in gets:
            same(app, "GET", path, t)
        for path in ["/api/admin/users", "/api/admin/support/tickets", "/api/admin/support/counts",
                     "/api/admin/question-reports", "/api/admin/question-reports/counts",
                     "/api/admin/predefined-tests?limit=100", "/api/admin/activity-logs", "/api/admin/activity-logs/users",
                     "/api/admin/activity-logs/devices/dev-compare", "/api/admin/offer-banner"]:
            same(app, "GET", path, a)

        # public rendering of a sample of questions, as the question renderer asks for them
        sample = [q for u in s["unsubmitted"] for q in u["questions"][:10]]
        for qid in sample:
            same(app, "GET", f"/api/public/questions/{qid}", None)
            same(app, "GET", f"/api/public/solutions/{qid}", None)

        # grading: the same answers on both sides
        styles = options_of(app)
        for u in s["unsubmitted"]:
            answers = [answer_for(i + 1, q, styles) for i, q in enumerate(u["questions"])]
            same(app, "POST", "/api/tests/submit", t, {"test_id": u["id"], "test_source": "user_generated",
                 "answers": answers, "time_taken_seconds": 77}, ignore=WRITE_TIME)
        if s["predefined"]:
            test = call(OLD[app], app, "GET", f"/api/predefined-tests/{s['predefined']}", token=t)[1].get("data") or {}
            qs = [q.get("question_id") or q.get("id") for q in test.get("questions", [])]
            same(app, "POST", "/api/tests/submit", t, {"test_id": s["predefined"], "test_source": "predefined",
                 "answers": [answer_for(i, q, styles) for i, q in enumerate(qs)], "time_taken_seconds": 5},
                 ignore=WRITE_TIME)
        for kind, attempts in (("pyq", s["pyq"]), ("dpp", s["dpp"])):
            if attempts.get("open"):
                same(app, "POST", f"/api/{kind}/attempts/{attempts['open']}/submit", t,
                     {"answers": [], "time_spent_sec": 200}, ignore=WRITE_TIME)
        same(app, "GET", "/api/tests/attempts/history", t, ignore=WRITE_TIME)
        print("verified", app, "problems so far:", len(problems), flush=True)


if __name__ == "__main__":
    {"seed": seed, "verify": verify}[sys.argv[1]]()
    for line in problems[:60]:
        print(line)
    print(f"{sys.argv[1]}: checks={checks} problems={len(problems)}")
