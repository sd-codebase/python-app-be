"""The "unfinished tests" limit.

An unfinished item is a generated test (full mock, subject or chapter test) that was not submitted, or a
previous-year paper attempt that is in progress and whose timer has not run out. Daily practice is deliberately
not counted and never checked: starting a daily set is always allowed.
"""
from datetime import datetime, timedelta

from fastapi import HTTPException, status

MAX_UNFINISHED = 5


async def unfinished_count(db, user_id: str, expire_days: int = 0) -> int:
    """`expire_days` > 0: a generated test left unfinished that long no longer counts, so nobody gets stuck at the limit
    (setting `unfinished_expire_days`, default 0 = never expire)."""
    query = {"user_id": user_id, "generation_status": "completed", "is_submitted": False}
    now = datetime.utcnow()
    if expire_days > 0:
        query["created_at"] = {"$gte": now - timedelta(days=expire_days)}
    generated = await db.generated_tests.count_documents(query)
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
    expire_days = int(await get_setting(db, "unfinished_expire_days", 0, {"id": user_id}) or 0)
    if await unfinished_count(db, user_id, expire_days) >= limit:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"You have {limit} or more unfinished tests or papers. Please finish or discard one before starting a new one.",
        )
