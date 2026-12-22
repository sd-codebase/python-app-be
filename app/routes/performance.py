"""Performance dashboard (Beta). Behind the `performance_dashboard` setting; numbers come from the user's own submitted attempts.
The dashboard unlocks after `performance_unlock_mocks` (default 3) full mocks taken with a time-tracking app version."""
from typing import Any, Dict

from fastapi import APIRouter, Depends, Request

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.routes.feature_flags import flag_on, get_setting
from app.utils import performance as perf
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/performance", tags=["performance"])

MAX_ATTEMPTS = 60


@router.get("/me", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("30/minute")
async def my_performance(request: Request, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    version = request.headers.get("x-app-version")
    platform = (request.headers.get("x-app-platform") or "").lower() or None
    if not await flag_on(db, "performance_dashboard", current_user, version, platform):
        return APIResponse(message="OK", data={"enabled": False})

    needed = await get_setting(db, "performance_unlock_mocks", perf.NEEDED_MOCKS_DEFAULT, current_user, version, platform)
    attempts = [a async for a in db.test_attempts.find({"user_id": current_user["id"]}, {"_id": 0}).sort("submitted_at", -1).limit(MAX_ATTEMPTS)]
    progress = perf.mock_progress(attempts, int(needed))
    if not progress["unlocked"]:
        return APIResponse(message="OK", data={"enabled": True, "beta": True, "progress": progress})

    qids = list({q["question_id"] for a in attempts for q in a.get("questions", [])})
    meta = {
        d["id"]: d
        async for d in db.questions.find({"id": {"$in": qids}}, {"_id": 0, "id": 1, "subject_id": 1, "chapter_id": 1, "topic_id": 1, "difficulty": 1})
    }
    subject_ids = list({m["subject_id"] for m in meta.values() if m.get("subject_id")})
    chapter_ids = list({m["chapter_id"] for m in meta.values() if m.get("chapter_id")})
    topic_ids = list({m["topic_id"] for m in meta.values() if m.get("topic_id")})
    names = {
        "topic": {d["id"]: d.get("name", "") async for d in db.topics.find({"id": {"$in": topic_ids}}, {"_id": 0, "id": 1, "name": 1})},
        "subject": {d["id"]: d.get("name", "") async for d in db.subjects.find({"id": {"$in": subject_ids}}, {"_id": 0, "id": 1, "name": 1})},
        "chapter": {d["id"]: d.get("name", "") async for d in db.chapters.find({"id": {"$in": chapter_ids}}, {"_id": 0, "id": 1, "name": 1})},
    }
    data = perf.compute(attempts, meta, names)
    data.update({"enabled": True, "beta": True, "progress": progress})
    return APIResponse(message="OK", data=data)
