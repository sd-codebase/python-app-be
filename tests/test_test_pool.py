"""Pre-built tests (test_pool): served for chapter, subject and full-mock tests, with safe fallbacks.

Needs mongomock-motor and httpx (dev-only). Run:  python -m tests.test_test_pool
Skips (exit 0) when they are not installed.
"""
import asyncio
import sys
from datetime import datetime

try:
    import httpx
    from mongomock_motor import AsyncMongoMockClient
except ImportError:
    print("skipped: pip install mongomock-motor httpx to run this test")
    sys.exit(0)

import app.main as main
import app.routes.tests as tests_routes
import app.routes.subjects as subjects_routes
import app.routes.chapters as chapters_routes
import app.routes.test_attempts as attempts_routes
import app.utils.unfinished_limit  # noqa: F401
from app.config import settings
from app.utils.rate_limiter import limiter
from app.dependencies import get_current_active_user

db = AsyncMongoMockClient()["test"]
for m in (tests_routes, subjects_routes, chapters_routes, attempts_routes):
    m.get_database = lambda: db
main.app.router.lifespan_context = None
limiter.enabled = False  # the generate endpoint allows 4 a minute
state = {"uid": "u1"}
main.app.dependency_overrides[get_current_active_user] = lambda: {"id": state["uid"], "full_name": "S", "role": "user"}
ok = 0


def check(cond, label):
    global ok
    if not cond:
        raise AssertionError(label)
    ok += 1
    print("  ok -", label)


def q(i, ch="ch1", sub="sub1", ans="a", **kw):
    return {"id": f"q{i}", "chapter_id": ch, "subject_id": sub, "course_id": "c1", "question": f"text {i}", "answer": ans,
            "options": {"a": "1", "b": "2"}, "is_active": True, **kw}


def pool(pid, test_type, ref, set_id, sections, minutes=15, name="Pool name", seq=1, status="active"):
    return {"id": pid, "test_type": test_type, "reference_id": ref, "reference_name": ref, "set_test_id": set_id,
            "set_test_name": name, "seq": seq, "total_questions": sum(len(s["question_ids"]) for s in sections),
            "time_limit_minutes": minutes, "sections": sections, "status": status, "batch": "t"}


def sec(ids, marks=4.0, neg=1.0, name="S", scoring=None):
    return {"name": name, "subject_id": "sub1", "marks_per_question": marks, "negative_marks": neg, "scoring": scoring, "question_ids": ids}


async def go(c, set_id, ref):
    r = await c.post("/api/user-tests/generate", json={"set_test_id": set_id, "reference_id": ref})
    assert r.status_code == 202, r.text
    tid = r.json()["data"]["id"]
    s = await c.get(f"/api/user-tests/{tid}/status")
    return tid, s.json()["data"]


async def main_test():
    t0 = datetime(2026, 1, 1)
    await db.chapters.insert_many([{"id": "ch1", "name": "Ch One", "subject_id": "sub1", "order_num": 1, "is_active": True, "created_at": t0, "updated_at": t0},
                                   {"id": "ch2", "name": "Ch Two (no pool test)", "subject_id": "sub1", "order_num": 2, "created_at": t0, "updated_at": t0},
                                   {"id": "chH", "name": "Hidden", "subject_id": "sub1", "order_num": 3, "is_active": False, "created_at": t0, "updated_at": t0}])
    await db.subjects.insert_many([{"id": "sub1", "name": "Sub", "course_id": "c1", "is_active": True, "created_at": t0, "updated_at": t0},
                                   {"id": "subH", "name": "Hidden sub", "course_id": "c1", "is_active": False, "created_at": t0, "updated_at": t0}])
    await db.courses.insert_one({"id": "c1", "name": "Course"})
    await db.questions.insert_many([q(i) for i in range(1, 31)] + [q(i, ch="ch2") for i in range(31, 41)])
    await db.set_tests.insert_many([
        {"id": "f-ch", "name": "Chapter format 20", "test_type": "chapter", "time_limit_minutes": 20, "question_count": 20, "is_active": True},
        {"id": "f-sub", "name": "Subject", "test_type": "subject", "time_limit_minutes": 60, "is_active": True,
         "sections": [{"name": "A", "question_count": 2, "marks_per_question": 4, "negative_marks": 1}]},
        {"id": "f-m1", "name": "Mock 1", "test_type": "course", "time_limit_minutes": 180, "is_active": True, "subject_sections": []},
        {"id": "f-m2", "name": "Mock 2", "test_type": "course", "time_limit_minutes": 120, "is_active": True, "subject_sections": []},
    ])
    await db.test_pool.insert_many([
        pool("p1", "chapter", "ch1", "f-ch", [sec([f"q{i}" for i in range(1, 6)], 2, 0.5)], minutes=10, name="Chapter 5 q", seq=1),
        pool("p2", "chapter", "ch1", "f-ch", [sec([f"q{i}" for i in range(6, 11)], 2, 0.5)], minutes=10, name="Chapter 5 q", seq=2),
        pool("ps", "subject", "sub1", "f-sub", [sec(["q11", "q12"], 4, 1, "A"), sec(["q13", "q14"], 3, 0, "B", scoring="partial")],
             minutes=45, name="Subject pool", seq=1),
        pool("m1", "course", "c1", "f-m1", [sec(["q15", "q16"], 1, 0)], minutes=90, name="Mock one", seq=1),
        pool("m2", "course", "c1", "f-m2", [sec(["q17", "q18"], 1, 0)], minutes=60, name="Mock two", seq=2),
    ])
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        print("chapter test from the pool")
        tid, st = await go(c, "f-ch", "ch1")
        check(st["generation_status"] == "completed", "completed")
        check(st["time_limit_minutes"] == 10 and st["total_questions"] == 5, "status returns the pool test's time (10) and count (5), not the format's 20")
        check(st["set_test_name"] == "Chapter 5 q", "test name is the pool test's")
        doc = await db.generated_tests.find_one({"id": tid})
        check(doc["pool_test_id"] in ("p1", "p2"), "pool_test_id saved")
        check({r["marks_per_question"] for r in doc["questions"]} == {2} and {r["negative_marks"] for r in doc["questions"]} == {0.5}, "marks come from the pool section")
        check(all(r["answer"] == "a" and r["user_answer"] is None for r in doc["questions"]), "answers read from the questions, nothing answered")
        check([r["question_id"] for r in doc["questions"]] in ([f"q{i}" for i in range(1, 6)], [f"q{i}" for i in range(6, 11)]), "questions in pool order")
        take = (await c.get(f"/api/user-tests/{tid}/take")).json()["data"]
        check(take["time_limit_minutes"] == 10 and len(take["questions"]) == 5, "take-test shows 10 minutes, 5 questions")
        lst = (await c.get("/api/user-tests")).json()["data"]
        check(lst[0]["time_limit_minutes"] == 10 and lst[0]["total_questions"] == 5, "list response carries time and count")

        print("same student, same chapter: a different test, then repeats allowed")
        tid2, _ = await go(c, "f-ch", "ch1")
        d2 = await db.generated_tests.find_one({"id": tid2})
        check(d2["pool_test_id"] != doc["pool_test_id"], "second test is a different pool test")
        tid3, st3 = await go(c, "f-ch", "ch1")
        check(st3["generation_status"] == "completed" and (await db.generated_tests.find_one({"id": tid3}))["pool_test_id"] in ("p1", "p2"), "all had: still gets a test (repeat)")
        state["uid"] = "u2"
        tid4, _ = await go(c, "f-ch", "ch1")
        check((await db.generated_tests.find_one({"id": tid4}))["pool_test_id"] in ("p1", "p2"), "another student gets pool tests too")
        state["uid"] = "u1"
        await db.generated_tests.delete_many({})  # keep the unfinished-test limit (5) out of the way

        print("subject test: all sections, own marks and scoring")
        tid, st = await go(c, "f-sub", "sub1")
        doc = await db.generated_tests.find_one({"id": tid})
        rows = doc["questions"]
        check([r["question_id"] for r in rows] == ["q11", "q12", "q13", "q14"], "sections in order")
        check([(r["marks_per_question"], r["negative_marks"], r["scoring"]) for r in rows] == [(4, 1, None)] * 2 + [(3, 0, "partial")] * 2, "each section keeps its marks and scoring")
        check(st["time_limit_minutes"] == 45, "45 minutes from the pool test")

        print("full mock: picked by format (set_test_id)")
        for _ in range(3):
            tid, st = await go(c, "f-m1", "c1")
            check((await db.generated_tests.find_one({"id": tid}))["pool_test_id"] == "m1" and st["time_limit_minutes"] == 90, "format 1 always gets mock one (90 min)")
        await db.generated_tests.delete_many({})
        tid, st = await go(c, "f-m2", "c1")
        check((await db.generated_tests.find_one({"id": tid}))["pool_test_id"] == "m2" and st["time_limit_minutes"] == 60, "format 2 gets mock two (60 min)")
        await db.generated_tests.delete_many({})

        print("fallbacks to selecting on the spot")
        tid, st = await go(c, "f-ch", "ch2")
        doc = await db.generated_tests.find_one({"id": tid})
        check(st["generation_status"] == "completed" and "pool_test_id" not in doc and st["total_questions"] == 10 and st["time_limit_minutes"] == 20, "chapter with no pool test: on the spot, format time")
        await db.test_pool.update_one({"id": "p1"}, {"$set": {"status": "retired"}})
        await db.test_pool.update_one({"id": "p2"}, {"$set": {"set_test_id": "other-format"}})
        tid, st = await go(c, "f-ch", "ch1")
        check("pool_test_id" not in await db.generated_tests.find_one({"id": tid}) and st["generation_status"] == "completed", "retired / other-format pool tests are never served")
        await db.test_pool.update_one({"id": "p1"}, {"$set": {"status": "active"}})
        await db.test_pool.update_one({"id": "p2"}, {"$set": {"set_test_id": "f-ch"}})
        await db.questions.update_one({"id": "q1"}, {"$set": {"is_active": False}})
        for _ in range(4):
            tid, _ = await go(c, "f-ch", "ch1")
            check((await db.generated_tests.find_one({"id": tid}))["pool_test_id"] == "p2", "a test with a deactivated question is skipped")
            await db.generated_tests.delete_many({"id": {"$ne": tid}})
        await db.generated_tests.delete_many({})
        await db.questions.update_one({"id": "q6"}, {"$set": {"is_active": False}})
        tid, st = await go(c, "f-ch", "ch1")
        check("pool_test_id" not in await db.generated_tests.find_one({"id": tid}) and st["generation_status"] == "completed", "every pool test broken: falls back to on the spot")
        await db.questions.update_many({}, {"$set": {"is_active": True}})
        await db.generated_tests.delete_many({})
        settings.test_pool_enabled = False
        tid, _ = await go(c, "f-ch", "ch1")
        check("pool_test_id" not in await db.generated_tests.find_one({"id": tid}), "switch TEST_POOL_ENABLED=false: back to on the spot")
        settings.test_pool_enabled = True
        await db.generated_tests.delete_many({})

        print("submit (the app's /api/tests/submit) scores with the test's own marks")
        tid, _ = await go(c, "f-ch", "ch1")
        take = (await c.get(f"/api/user-tests/{tid}/take")).json()["data"]
        body = {"test_id": tid, "test_source": "user_generated", "time_taken_seconds": 60,
                "answers": [{"question_id": x["question_id"], "user_answer": "a"} for x in take["questions"][:4]] + [{"question_id": take["questions"][4]["question_id"], "user_answer": "b"}]}
        r = await c.post("/api/tests/submit", json=body)
        d = r.json()["data"]
        check(r.status_code == 200 and d["score"] == 7.5 and d["max_score"] == 10, f"4 right x 2 - 1 wrong x 0.5 = 7.5 out of 10 (got {d.get('score')} of {d.get('max_score')})")

        print("hidden subjects and chapters")
        names = [x["name"] for x in (await c.get("/api/chapters/?skip=0&limit=1000")).json()["data"]]
        check("Hidden" not in names and "Ch One" in names and "Ch Two (no pool test)" in names, "chapter list leaves out the hidden one (a chapter without the field stays)")
        names = [x["name"] for x in (await c.get("/api/subjects/?skip=0&limit=1000")).json()["data"]]
        check("Hidden sub" not in names and "Sub" in names, "subject list leaves out the hidden one")
        check(len((await c.get("/api/chapters/?is_active=false")).json()["data"]) == 1, "asking for is_active=false still returns hidden items")
        await db.set_tests.insert_one({"id": "f-ch2", "name": "x", "test_type": "chapter", "time_limit_minutes": 5, "is_active": True})
        r = await c.post("/api/user-tests/generate", json={"set_test_id": "f-ch2", "reference_id": "chH"})
        check(r.status_code == 400, "new test on a hidden chapter is refused")
        r = await c.post("/api/user-tests/generate", json={"set_test_id": "f-ch2", "reference_id": "ch2"})
        check(r.status_code == 202, "a visible chapter is fine")


asyncio.run(main_test())
print(f"\n{ok} checks passed")
