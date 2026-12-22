"""The "unfinished tests" limit.

An unfinished item is a generated test (full mock, subject or chapter test) that was not submitted, or a
previous-year paper attempt that is in progress and whose timer has not run out. Daily practice is deliberately
not counted and never checked: starting a daily set is always allowed.
"""
from datetime import datetime

from fastapi import HTTPException, status

MAX_UNFINISHED = 5


async def unfinished_count(db, user_id: str) -> int:
    generated = await db.generated_tests.count_documents(
        {"user_id": user_id, "generation_status": "completed", "is_submitted": False}
    )
    now = datetime.utcnow()
    papers = 0
    async for a in db.pyq_attempts.find({"user_id": user_id, "status": "in_progress"}, {"_id": 0, "started_at": 1, "duration_minutes": 1}):
        elapsed = (now - a["started_at"]).total_seconds()
        if (a.get("duration_minutes") or 0) * 60 - elapsed > 0:  # an expired attempt is no longer unfinished
            papers += 1
    return generated + papers


async def ensure_can_start_new(db, user_id: str) -> None:
    """Raise 400 when the user already has the maximum unfinished tests or papers (setting `max_unfinished_tests`, default 5)."""
    from app.routes.feature_flags import get_setting
    limit = await get_setting(db, "max_unfinished_tests", MAX_UNFINISHED, {"id": user_id})
    if await unfinished_count(db, user_id) >= limit:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"You have {limit} or more unfinished tests or papers. Please complete or delete one before starting a new one.",
        )
