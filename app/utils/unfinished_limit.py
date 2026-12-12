"""The "3 unfinished tests" limit.

An unfinished item is a generated test (full mock, subject or chapter test) that was not submitted, or a
previous-year paper attempt that is in progress and whose timer has not run out. Daily practice is deliberately
not counted and never checked: starting a daily set is always allowed.
"""
from datetime import datetime, timedelta

from fastapi import HTTPException, status

MAX_UNFINISHED = 3
# Generation takes seconds; one still waiting after this was lost, for example to a server restart
GENERATION_TIMEOUT = timedelta(minutes=5)


async def unfinished_count(db, user_id: str) -> int:
    generated = await db.generated_tests.count_documents(
        {"user_id": user_id, "generation_status": "completed", "is_submitted": False}
    )
    now = datetime.utcnow()
    # tests still being generated count too, or several requests sent together would all pass
    generating = await db.generated_tests.count_documents(
        {"user_id": user_id, "generation_status": {"$in": ["pending", "in_progress"]},
         "created_at": {"$gte": now - GENERATION_TIMEOUT}}
    )
    papers = 0
    async for a in db.pyq_attempts.find({"user_id": user_id, "status": "in_progress"}, {"_id": 0, "started_at": 1, "duration_minutes": 1}):
        elapsed = (now - a["started_at"]).total_seconds()
        if (a.get("duration_minutes") or 0) * 60 - elapsed > 0:  # an expired attempt is no longer unfinished
            papers += 1
    return generated + generating + papers


async def ensure_can_start_new(db, user_id: str) -> None:
    """Raise 400 when the user already has MAX_UNFINISHED unfinished tests or papers."""
    if await unfinished_count(db, user_id) >= MAX_UNFINISHED:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You have 3 or more unfinished tests or papers. Please complete or delete one before starting a new one.",
        )
