"""Admin dashboard API for the performance dashboard's AI insights (`/admin/performance-ai`).
Lives on the admin-ui-api branch only. Users never trigger Gemini: the admin generates insights here and the app just shows them
(app side: GET /performance/me -> `ai`)."""
import asyncio
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.database import get_database
from app.dependencies import require_admin
from app.models.response import APIResponse
from app.routes.performance import MAX_ATTEMPTS, dashboard_numbers
from app.routes.feature_flags import get_setting
from app.utils import performance as perf
from app.utils.gemini_insights import GeminiError, anonymous_summary, generate

admin_router = APIRouter(prefix="/admin/performance-ai", tags=["admin-performance-ai"])


DEFAULT_MODEL = "gemini-2.5-flash"


async def _secret(db) -> Dict[str, str]:
    """Key and model from the database (never returned by any endpoint)."""
    doc = await db.app_secrets.find_one({"_id": "gemini"}) or {}
    return {"api_key": doc.get("api_key", ""), "model": doc.get("model") or DEFAULT_MODEL}


async def _require_flag(db) -> None:
    """The performance_ai setting must be ON (globally) before the admin can call Gemini."""
    f = await db.feature_flags.find_one({"key": "performance_ai"}, {"_id": 0, "enabled": 1})
    if not (f and f.get("enabled")):
        raise HTTPException(status_code=403, detail="Turn on the performance_ai setting first (App settings), then generate.")


class ConfigBody(BaseModel):
    api_key: Optional[str] = Field(None, max_length=200)
    model: Optional[str] = Field(None, max_length=60)


class GenerateBody(BaseModel):
    language: str = Field("English", max_length=30)


class BatchBody(GenerateBody):
    limit: int = Field(5, ge=1, le=20)
    only_missing: bool = True


async def _make(db, user_id: str, language: str) -> Dict[str, Any]:
    """Generate and store insights for one user. Raises HTTPException with a readable reason."""
    await _require_flag(db)
    sec = await _secret(db)
    attempts = [a async for a in db.test_attempts.find({"user_id": user_id}, {"_id": 0}).sort("submitted_at", -1).limit(MAX_ATTEMPTS)]
    needed = int(await get_setting(db, "performance_unlock_mocks", perf.NEEDED_MOCKS_DEFAULT, {"id": user_id}, None, None))
    progress = perf.mock_progress(attempts, needed)
    if not progress["unlocked"]:
        raise HTTPException(status_code=409, detail=f"Dashboard not unlocked yet ({progress['done']}/{progress['needed']} full mocks)")
    numbers, extras = await dashboard_numbers(db, attempts, with_extras=True)
    try:
        course = ((await db.courses.find_one({}, {"_id": 0, "name": 1})) or {}).get("name", "")
        out = await generate(anonymous_summary(numbers, extras, course), language, sec["api_key"], sec["model"])
    except GeminiError as e:
        raise HTTPException(status_code=502, detail=str(e))
    doc = {"user_id": user_id, **out, "language": language, "model": sec["model"], "based_on_tests": numbers["overall"]["tests"], "generated_at": datetime.utcnow().isoformat() + "Z"}
    await db.performance_ai.replace_one({"user_id": user_id}, doc, upsert=True)
    return doc


@admin_router.get("", response_model=APIResponse[Dict[str, Any]])
async def overview(limit: int = 100, admin: dict = Depends(require_admin)):
    """Users with at least one full mock, newest first, with whether they already have AI insights."""
    db = get_database()
    rows = await db.test_attempts.aggregate([
        {"$match": {"test_type": "course"}},
        {"$group": {"_id": "$user_id", "mocks": {"$sum": 1}, "last": {"$max": "$submitted_at"}}},
        {"$sort": {"last": -1}},
        {"$limit": max(1, min(limit, 300))},
    ]).to_list(length=300)
    ids = [r["_id"] for r in rows]
    users = {u["id"]: u async for u in db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1})}
    ai = {d["user_id"]: d async for d in db.performance_ai.find({"user_id": {"$in": ids}}, {"_id": 0, "user_id": 1, "generated_at": 1, "based_on_tests": 1})}
    out = [
        {"user_id": i, "name": users.get(i, {}).get("full_name"), "whatsapp": users.get(i, {}).get("whatsapp_number"), "mocks": r["mocks"],
         "ai": bool(ai.get(i)), "generated_at": ai.get(i, {}).get("generated_at")}
        for r in rows for i in [r["_id"]]
    ]
    sec = await _secret(db)
    flag = await db.feature_flags.find_one({"key": "performance_ai"}, {"_id": 0, "enabled": 1})
    return APIResponse(message="OK", data={"key_set": bool(sec["api_key"]), "model": sec["model"], "flag_on": bool(flag and flag.get("enabled")), "users": out, "with_ai": await db.performance_ai.count_documents({})})


@admin_router.put("/config", response_model=APIResponse[Dict[str, Any]])
async def save_config(body: ConfigBody, admin: dict = Depends(require_admin)):
    """Save the Gemini key and/or model in the database. The key is write-only: no endpoint ever returns it."""
    db = get_database()
    upd = {}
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


@admin_router.get("/{user_id}", response_model=APIResponse[Optional[Dict[str, Any]]])
async def get_one(user_id: str, admin: dict = Depends(require_admin)):
    return APIResponse(message="OK", data=await get_database().performance_ai.find_one({"user_id": user_id}, {"_id": 0}))


@admin_router.post("/batch", response_model=APIResponse[Dict[str, Any]])
async def batch(body: BatchBody, admin: dict = Depends(require_admin)):
    """Generate for up to `limit` users one by one (small pause between calls, free-tier friendly). Stops on a Gemini limit."""
    db = get_database()
    await _require_flag(db)
    have = {d["user_id"] async for d in db.performance_ai.find({}, {"_id": 0, "user_id": 1})} if body.only_missing else set()
    cands = await db.test_attempts.aggregate([
        {"$match": {"test_type": "course"}}, {"$group": {"_id": "$user_id", "last": {"$max": "$submitted_at"}}}, {"$sort": {"last": -1}}, {"$limit": 300},
    ]).to_list(length=300)
    done, skipped, failed = [], [], []
    for c in cands:
        uid = c["_id"]
        if uid in have:
            continue
        if len(done) >= body.limit:
            break
        try:
            await _make(db, uid, body.language)
            done.append(uid)
        except HTTPException as e:
            (skipped if e.status_code == 409 else failed).append({"user_id": uid, "reason": e.detail})
            if e.status_code == 502 and "limit" in str(e.detail).lower():
                break
        await asyncio.sleep(4)
    return APIResponse(message="OK", data={"generated": len(done), "skipped_not_unlocked": len(skipped), "failed": failed})


@admin_router.post("/{user_id}/generate", response_model=APIResponse[Dict[str, Any]])
async def generate_one(user_id: str, body: GenerateBody, admin: dict = Depends(require_admin)):
    return APIResponse(message="Generated", data=await _make(get_database(), user_id, body.language))


@admin_router.delete("/{user_id}", response_model=APIResponse[Dict[str, Any]])
async def remove(user_id: str, admin: dict = Depends(require_admin)):
    r = await get_database().performance_ai.delete_one({"user_id": user_id})
    return APIResponse(message="Removed", data={"deleted": r.deleted_count})
