"""Mistake notebook storage. Called after a test is saved; light on purpose (no question look-ups beyond ids).

user_mistakes: one document per (user, question). A wrong answer opens it (retry after 3 days); answering the same question again
later moves it along the retry schedule; right twice in a row resolves it. The reason guess is worked out when the notebook is read.
"""
from datetime import datetime, timedelta
from typing import Optional
from uuid import uuid4

from app.utils import perf_v2

_indexes_ready = False


async def _ensure_indexes(db) -> None:
    global _indexes_ready
    if _indexes_ready:
        return
    await db.user_mistakes.create_index([("user_id", 1), ("question_id", 1)], unique=True)
    await db.user_mistakes.create_index([("user_id", 1), ("status", 1), ("next_retry_at", 1)])
    _indexes_ready = True


async def record_attempt(db, user_id: str, attempt: dict, now: Optional[datetime] = None) -> None:
    """Update the notebook from one saved attempt: retries first, then new wrong answers."""
    qs = attempt.get("questions") or []
    if not qs:
        return
    await _ensure_indexes(db)
    now = now or datetime.utcnow()
    qids = [q.get("question_id") for q in qs if q.get("question_id")]
    existing = {d["question_id"]: d async for d in db.user_mistakes.find({"user_id": user_id, "question_id": {"$in": qids}}, {"_id": 0})}
    test_seconds = attempt.get("time_taken_seconds")
    for q in qs:
        qid = q.get("question_id")
        st = perf_v2._status(q)
        if not qid or st not in ("correct", "wrong"):
            continue
        doc = existing.get(qid)
        if doc and doc.get("status") == "open":
            # Answered again: counts as a retry, whether it came from the notebook or from another test
            await db.user_mistakes.update_one({"user_id": user_id, "question_id": qid}, {"$set": perf_v2.after_retry(doc, st == "correct", now)})
        elif st == "wrong":
            fields = {
                "status": "open", "tries": 0, "right_streak": 0, "next_retry_at": now + timedelta(days=perf_v2.RULES["retry_days"][0]),
                "attempt_id": attempt.get("id"), "test_type": attempt.get("test_type"), "user_answer": q.get("user_answer"),
                "correct_answer": q.get("correct_answer"), "time_spent_seconds": q.get("time_spent_seconds"),
                "test_seconds": test_seconds, "test_questions": len(qs), "wrong_at": now, "reason_final": None,
            }
            await db.user_mistakes.update_one(
                {"user_id": user_id, "question_id": qid},
                {"$set": fields, "$setOnInsert": {"id": str(uuid4()), "user_id": user_id, "question_id": qid, "created_at": now}},
                upsert=True,
            )
