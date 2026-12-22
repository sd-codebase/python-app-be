"""Admin dashboard API for the performance dashboard's AI insights (`/admin/performance-ai`).
Lives on the admin-ui-api branch only. Users never trigger Gemini. The flow is:
  1. the admin sees students with at least N REALISTIC full mocks (utils/realistic_mocks.py)
  2. Generate -> a DRAFT is stored (nothing visible to the student)
  3. the admin previews the student's dashboard with the draft
  4. Publish -> the student sees it (app side: GET /performance/me -> `ai`, from `published`); Unpublish hides it again."""
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.database import get_database
from app.dependencies import require_admin
from app.models.response import APIResponse
from app.routes.feature_flags import get_setting
from app.routes.performance import MAX_ATTEMPTS, dashboard_numbers
from app.utils import performance as perf
from app.utils.gemini_insights import GeminiError, anonymous_summary, generate
from app.utils.realistic_mocks import is_realistic_mock, mock_pipeline

admin_router = APIRouter(prefix="/admin/performance-ai", tags=["admin-performance-ai"])

DEFAULT_MODEL = "gemini-3.5-flash-lite"


async def _secret(db) -> Dict[str, str]:
    """Key and model from the database (never returned by any endpoint)."""
    doc = await db.app_secrets.find_one({"_id": "gemini"}) or {}
    return {"api_key": doc.get("api_key", ""), "model": doc.get("model") or DEFAULT_MODEL}


async def _flag_on(db) -> bool:
    f = await db.feature_flags.find_one({"key": "performance_ai"}, {"_id": 0, "enabled": 1})
    return bool(f and f.get("enabled"))


async def _require_flag(db) -> None:
    """The performance_ai setting must be ON (globally) before the admin can call Gemini or publish."""
    if not await _flag_on(db):
        raise HTTPException(status_code=403, detail="Turn on the performance_ai setting first (App settings).")


async def _needed(db) -> int:
    return int(await get_setting(db, "performance_unlock_mocks", perf.NEEDED_MOCKS_DEFAULT, {"id": "admin"}, None, None))


class ConfigBody(BaseModel):
    api_key: Optional[str] = Field(None, max_length=200)
    model: Optional[str] = Field(None, max_length=60)


class GenerateBody(BaseModel):
    language: str = Field("English", max_length=30)


async def _realistic_counts(db, user_ids: Optional[list] = None) -> Dict[str, int]:
    rows = await db.test_attempts.aggregate(mock_pipeline(user_ids)).to_list(length=4000)
    counts: Dict[str, int] = defaultdict(int)
    for r in rows:
        if is_realistic_mock(r):
            counts[r["user_id"]] += 1
    return counts


async def _make_draft(db, user_id: str, language: str) -> Dict[str, Any]:
    await _require_flag(db)
    sec = await _secret(db)
    needed = await _needed(db)
    real = (await _realistic_counts(db, [user_id])).get(user_id, 0)
    if real < needed:
        raise HTTPException(status_code=409, detail=f"Only {real} realistic full mocks ({needed} needed)")
    attempts = [a async for a in db.test_attempts.find({"user_id": user_id}, {"_id": 0}).sort("submitted_at", -1).limit(MAX_ATTEMPTS)]
    numbers, extras = await dashboard_numbers(db, attempts, with_extras=True)
    try:
        course = ((await db.courses.find_one({}, {"_id": 0, "name": 1})) or {}).get("name", "")
        out = await generate(anonymous_summary(numbers, extras, course), language, sec["api_key"], sec["model"])
    except GeminiError as e:
        raise HTTPException(status_code=502, detail=str(e))
    draft = {**out, "language": language, "model": sec["model"], "based_on_tests": numbers["overall"]["tests"], "generated_at": datetime.utcnow().isoformat() + "Z"}
    await db.performance_ai.update_one({"user_id": user_id}, {"$set": {"user_id": user_id, "draft": draft}}, upsert=True)
    return draft


def _status(doc: Optional[dict]) -> str:
    if not doc:
        return "none"
    if doc.get("published") and doc.get("draft") and doc["draft"].get("generated_at") != doc["published"].get("generated_at"):
        return "draft_newer"
    if doc.get("published"):
        return "published"
    return "draft" if doc.get("draft") else "none"


@admin_router.get("", response_model=APIResponse[Dict[str, Any]])
async def overview(admin: dict = Depends(require_admin)):
    """Students with at least N realistic full mocks, newest first, with the state of their AI insights."""
    db = get_database()
    needed = await _needed(db)
    counts = await _realistic_counts(db)
    eligible = [u for u, c in counts.items() if c >= needed]
    latest = {r["_id"]: r["last"] async for r in db.test_attempts.aggregate([
        {"$match": {"user_id": {"$in": eligible}, "test_type": "course"}}, {"$group": {"_id": "$user_id", "last": {"$max": "$submitted_at"}}}])}
    eligible.sort(key=lambda u: latest.get(u) or datetime.min, reverse=True)
    eligible = eligible[:200]
    users = {u["id"]: u async for u in db.users.find({"id": {"$in": eligible}}, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1})}
    docs = {d["user_id"]: d async for d in db.performance_ai.find({"user_id": {"$in": eligible}}, {"_id": 0})}
    rows = [
        {"user_id": u, "name": users.get(u, {}).get("full_name"), "whatsapp": users.get(u, {}).get("whatsapp_number"), "realistic_mocks": counts[u],
         "status": _status(docs.get(u)), "generated_at": (docs.get(u, {}).get("draft") or {}).get("generated_at"),
         "published_at": (docs.get(u, {}).get("published") or {}).get("published_at")}
        for u in eligible
    ]
    sec = await _secret(db)
    return APIResponse(message="OK", data={"key_set": bool(sec["api_key"]), "model": sec["model"], "flag_on": await _flag_on(db), "needed": needed,
                                           "published": await db.performance_ai.count_documents({"published": {"$exists": True}}), "users": rows})


@admin_router.put("/config", response_model=APIResponse[Dict[str, Any]])
async def save_config(body: ConfigBody, admin: dict = Depends(require_admin)):
    """Save the Gemini key and/or model in the database. The key is write-only: no endpoint ever returns it."""
    db = get_database()
    upd: Dict[str, Any] = {}
    if body.api_key is not None and body.api_key.strip():
        upd["api_key"] = body.api_key.strip()
    if body.model is not None and body.model.strip():
        upd["model"] = body.model.strip()
    if not upd:
        raise HTTPException(status_code=422, detail="Nothing to save")
    upd["updated_at"] = datetime.utcnow()
    await db.app_secrets.update_one({"_id": "gemini"}, {"$set": upd}, upsert=True)
    sec = await _secret(db)
    return APIResponse(message="Saved", data={"key_set": bool(sec["api_key"]), "model": sec["model"]})


@admin_router.delete("/config/key", response_model=APIResponse[Dict[str, Any]])
async def delete_key(admin: dict = Depends(require_admin)):
    await get_database().app_secrets.update_one({"_id": "gemini"}, {"$unset": {"api_key": ""}})
    return APIResponse(message="Removed", data={"key_set": False})


@admin_router.get("/{user_id}/preview", response_model=APIResponse[Dict[str, Any]])
async def preview(user_id: str, admin: dict = Depends(require_admin)):
    """What the student's web dashboard will show, with the DRAFT AI insights, so the admin can check it before publishing."""
    db = get_database()
    attempts = [a async for a in db.test_attempts.find({"user_id": user_id}, {"_id": 0}).sort("submitted_at", -1).limit(MAX_ATTEMPTS)]
    if not attempts:
        raise HTTPException(status_code=404, detail="No tests for this student")
    numbers, extras = await dashboard_numbers(db, attempts, with_extras=True)
    doc = await db.performance_ai.find_one({"user_id": user_id}, {"_id": 0}) or {}
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "full_name": 1, "whatsapp_number": 1}) or {}
    return APIResponse(message="OK", data={"user": user, "numbers": numbers, "web": extras, "draft": doc.get("draft"), "published": doc.get("published"), "status": _status(doc or None)})


@admin_router.post("/{user_id}/generate", response_model=APIResponse[Dict[str, Any]])
async def generate_one(user_id: str, body: GenerateBody, admin: dict = Depends(require_admin)):
    """Creates a DRAFT only. The student sees nothing until Publish."""
    return APIResponse(message="Draft generated", data=await _make_draft(get_database(), user_id, body.language))


@admin_router.post("/{user_id}/publish", response_model=APIResponse[Dict[str, Any]])
async def publish(user_id: str, admin: dict = Depends(require_admin)):
    db = get_database()
    await _require_flag(db)
    doc = await db.performance_ai.find_one({"user_id": user_id}, {"_id": 0, "draft": 1})
    if not doc or not doc.get("draft"):
        raise HTTPException(status_code=409, detail="Generate a draft first")
    pub = {**doc["draft"], "published_at": datetime.utcnow().isoformat() + "Z", "published_by": admin.get("id")}
    await db.performance_ai.update_one({"user_id": user_id}, {"$set": {"published": pub}})
    return APIResponse(message="Published", data={"published_at": pub["published_at"]})


@admin_router.post("/{user_id}/unpublish", response_model=APIResponse[Dict[str, Any]])
async def unpublish(user_id: str, admin: dict = Depends(require_admin)):
    r = await get_database().performance_ai.update_one({"user_id": user_id}, {"$unset": {"published": ""}})
    return APIResponse(message="Unpublished", data={"changed": r.modified_count})


@admin_router.delete("/{user_id}", response_model=APIResponse[Dict[str, Any]])
async def remove(user_id: str, admin: dict = Depends(require_admin)):
    r = await get_database().performance_ai.delete_one({"user_id": user_id})
    return APIResponse(message="Removed", data={"deleted": r.deleted_count})
