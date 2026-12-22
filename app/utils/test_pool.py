"""Pre-built tests (collection `test_pool`).

When a student asks for a chapter, subject or full-mock test, hand out a ready test they have not had
before instead of selecting questions on the spot. Returns None whenever it cannot (no pool test, the
requested format is not the one the pool was built for, every candidate has a missing or deactivated
question) so the caller falls back to the normal on-the-spot selection.

Count, time, marks, negative marks and scoring all come from the pool test, never from the current format.
"""
import random
from typing import List, Optional

from app.models.test import TestQuestion

POOL_TYPES = ("chapter", "subject", "course")
MAX_CANDIDATES = 5  # pool tests tried before giving up and selecting on the spot

_QUESTION_FIELDS = {"_id": 0, "id": 1, "answer": 1, "has_integer_answer": 1, "type": 1}


async def build_rows(db, pool: dict) -> Optional[List[dict]]:
    """TestQuestion rows in pool order, or None if any question is missing, inactive or has no answer."""
    sections = pool.get("sections") or []
    qids = [qid for s in sections for qid in s.get("question_ids", [])]
    if not qids or len(set(qids)) != len(qids):
        return None
    cursor = db.questions.find(
        {"id": {"$in": qids}, "is_active": {"$ne": False}, "answer": {"$nin": ["", None]}},
        _QUESTION_FIELDS,
    )
    found = {q["id"]: q async for q in cursor}
    if len(found) != len(qids):
        return None
    rows = []
    for s in sections:
        for qid in s.get("question_ids", []):
            q = found[qid]
            rows.append(TestQuestion(
                question_id=qid,
                has_integer_answer=q.get("has_integer_answer", False),
                answer=q["answer"],
                user_answer=None,
                marks_per_question=s.get("marks_per_question", 4.0),
                negative_marks=s.get("negative_marks", 0.0),
                type=q.get("type"),
                scoring=s.get("scoring"),
            ).model_dump())
    return rows


async def pick_pool_test(db, test_type: str, reference_id: str, set_test_id: str, user_id: str) -> Optional[dict]:
    """{"pool": <pool doc>, "rows": [...]} for a test the student has not had, else None."""
    if test_type not in POOL_TYPES or not set_test_id:
        return None
    query = {"test_type": test_type, "reference_id": reference_id, "set_test_id": set_test_id, "status": "active"}
    ids = [d["id"] async for d in db.test_pool.find(query, {"_id": 0, "id": 1})]
    if not ids:
        return None
    used = set(await db.generated_tests.distinct(
        "pool_test_id", {"user_id": user_id, "reference_id": reference_id, "pool_test_id": {"$in": ids}}
    ))
    fresh = [i for i in ids if i not in used]
    seen = [i for i in ids if i in used]
    random.shuffle(fresh)
    random.shuffle(seen)
    candidates = fresh + seen  # a test the student has not had first; a repeat rather than refusing
    for pid in candidates[:MAX_CANDIDATES]:
        pool = await db.test_pool.find_one({"id": pid, "status": "active"}, {"_id": 0})
        if not pool:
            continue
        rows = await build_rows(db, pool)
        if rows:
            return {"pool": pool, "rows": rows}
    return None
