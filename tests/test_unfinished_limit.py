"""The limit of 5 unfinished tests counts generated tests and previous-year paper attempts together.
Daily practice is never counted or checked.

Needs mongomock-motor and httpx (dev-only). Run:  python -m tests.test_unfinished_limit
Skips (exit 0) when they are not installed.
"""
import asyncio
import sys
from datetime import datetime, timedelta

try:
    import httpx
    from mongomock_motor import AsyncMongoMockClient
except ImportError:
    print("skipped: pip install mongomock-motor httpx to run this test")
    sys.exit(0)

import app.main as main
import app.routes.pyq as pyq
import app.routes.tests as tests_routes
import app.routes.dpp as dpp
from app.dependencies import get_current_active_user
from app.utils.unfinished_limit import unfinished_count

db = AsyncMongoMockClient()["test"]
for m in (pyq, tests_routes, dpp):
    m.get_database = lambda: db
main.app.router.lifespan_context = None
USER = {"id": "u1", "full_name": "Student", "role": "user"}
main.app.dependency_overrides[get_current_active_user] = lambda: USER
ok = 0


def check(cond, label):
    global ok
    if not cond:
        raise AssertionError(label)
    ok += 1
    print("  ok -", label)


def attempt(i, paper, minutes_ago=5, duration=180):
    return {"id": f"a{i}", "user_id": "u1", "paper_id": paper, "paper_slug": paper, "paper_title": paper, "attempt_no": 1,
            "status": "in_progress", "duration_minutes": duration, "total_questions": 1, "answers": {},
            "started_at": datetime.utcnow() - timedelta(minutes=minutes_ago), "submitted_at": None}


async def main_test():
    now = datetime.utcnow()
    for slug in ("p1", "p2", "p3", "p4"):
        await db.pyq_papers.insert_one({"id": slug, "slug": slug, "title": slug, "status": "published", "duration_minutes": 180})
        await db.pyq_questions.insert_one({"id": f"q-{slug}", "paper_id": slug, "order": 1, "question": "x", "options": [], "answer": "a"})

    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        check(await unfinished_count(db, "u1") == 0, "starts at 0")

        # 2 papers in progress + 3 generated tests = 5
        await db.pyq_attempts.insert_many([attempt(1, "p1"), attempt(2, "p2")])
        await db.generated_tests.insert_many([{"id": g, "user_id": "u1", "generation_status": "completed", "is_submitted": False} for g in ("g1", "g4", "g5")])
        check(await unfinished_count(db, "u1") == 5, "2 papers + 3 generated tests = 5")

        r = await c.post("/api/pyq/papers/p3/start")
        check(r.status_code == 400 and "5 or more unfinished" in r.text, f"new paper blocked at 5 -> {r.status_code}")
        r = await c.post("/api/pyq/papers/p1/start")
        check(r.status_code == 201 and r.json()["message"] == "Resuming existing attempt", "resuming a paper already in progress is allowed at 5")
        r = await c.post("/api/user-tests/generate", json={"set_test_id": "x", "reference_id": "y"})
        check(r.status_code == 400 and "5 or more unfinished" in r.text, f"generating a test blocked at 5 -> {r.status_code}")

        # an expired paper attempt is not unfinished
        await db.pyq_attempts.update_one({"id": "a1"}, {"$set": {"started_at": now - timedelta(hours=4)}})
        check(await unfinished_count(db, "u1") == 4, "expired paper attempt is not counted")
        r = await c.post("/api/pyq/papers/p3/start")
        check(r.status_code == 201, f"new paper allowed at 4 -> {r.status_code}")
        check(await unfinished_count(db, "u1") == 5, "now 5 again")
        r = await c.post("/api/pyq/papers/p4/start")
        check(r.status_code == 400, "6th blocked")

        # submitted attempts and other users do not count
        await db.pyq_attempts.update_one({"id": "a2"}, {"$set": {"status": "submitted"}})
        check(await unfinished_count(db, "u1") == 4, "submitted paper is not counted")
        await db.generated_tests.insert_one({"id": "g2", "user_id": "u2", "generation_status": "completed", "is_submitted": False})
        check(await unfinished_count(db, "u1") == 4, "another user's tests are not counted")

        # Daily practice: 5 unfinished items must not block starting a daily set
        await db.generated_tests.insert_one({"id": "g3", "user_id": "u1", "generation_status": "completed", "is_submitted": False})
        check(await unfinished_count(db, "u1") == 5, "back at 5")
        import inspect
        src = inspect.getsource(dpp)
        check("unfinished_limit" not in src and "ensure_can_start_new" not in src, "daily practice module never checks the limit")

    print(f"\n{ok} checks passed")


asyncio.run(main_test())
