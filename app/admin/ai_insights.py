"""AI insights for the performance dashboard. Only an admin triggers Gemini, never a student.

  1. the list shows students with at least N REALISTIC full mocks (ai/realistic_mocks.py)
  2. Generate stores a DRAFT (the student sees nothing)
  3. Preview shows the student's dashboard numbers with the draft
  4. Publish copies the draft to `published`, which is what the student's web dashboard reads; Unpublish hides it

The Gemini key is saved in the admin database (admin_panel.app_secrets), write-only: no endpoint returns it.
Reads use the read-only database user; only the performance_ai collection of the picked app is written, with the edit user.
"""
from collections import defaultdict
from datetime import datetime
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.admin.ai import performance as perf
from app.admin.ai.gemini_insights import GeminiError, anonymous_summary, generate, list_models
from app.admin.ai.realistic_mocks import is_realistic_mock, mock_pipeline
from app.admin.auth import audit, require_admin_session
from app.admin.db import app_db, edit_db, panel
from app.admin.safe import clean

router = APIRouter(prefix="/apps/{app}/ai-insights", tags=["admin-ai-insights"], dependencies=[Depends(require_admin_session)])

DEFAULT_MODEL = "gemini-3.5-flash-lite"  # gemini-2.5-flash is refused for new keys (2026-12)
MAX_ATTEMPTS = 60
MS = 20000


async def _secret() -> Dict[str, str]:
    doc = await panel().app_secrets.find_one({"_id": "gemini"}) or {}
    return {"api_key": doc.get("api_key", ""), "model": doc.get("model") or DEFAULT_MODEL}


async def _flag_on(db) -> bool:
    f = await db.feature_flags.find_one({"key": "performance_ai"}, {"_id": 0, "enabled": 1})
    return bool(f and f.get("enabled"))


async def _needed(db) -> int:
    doc = await db.feature_flags.find_one({"key": "performance_unlock_mocks"}, {"_id": 0, "value": 1})
    value = (doc or {}).get("value")
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else perf.NEEDED_MOCKS_DEFAULT


async def _realistic_counts(db, user_ids: Optional[list] = None) -> Dict[str, int]:
    rows = await db.test_attempts.aggregate(mock_pipeline(user_ids), maxTimeMS=MS).to_list(length=4000)
    counts: Dict[str, int] = defaultdict(int)
    for r in rows:
        if is_realistic_mock(r):
            counts[r["user_id"]] += 1
    return counts


async def _fill_missing_ranks(db, attempts: list) -> None:
    """Rank prediction comes from our static exam data (score to percentile), so a full mock that has no stored rank
    can still get one. Done in memory for the dashboard only; nothing is written to the attempt."""
    from app.utils.rank_prediction import get_rank_prediction_from_test

    for a in attempts:
        if a.get("test_type") != "course" or a.get("rank_prediction") or not a.get("reference_id") or a.get("max_score") is None:
            continue
        try:
            a["rank_prediction"] = await get_rank_prediction_from_test(db, a.get("score") or 0, a["max_score"], "course", a["reference_id"])
        except Exception:  # a missing exam config must not break the dashboard
            a["rank_prediction"] = None


async def _numbers(db, attempts: list):
    await _fill_missing_ranks(db, attempts)
    qids = list({q["question_id"] for a in attempts for q in a.get("questions", [])})
    meta = {d["id"]: d async for d in db.questions.find({"id": {"$in": qids}}, {"_id": 0, "id": 1, "subject_id": 1, "chapter_id": 1, "topic_id": 1, "difficulty": 1})}

    async def names_of(collection, key):
        ids = list({m[key] for m in meta.values() if m.get(key)})
        return {d["id"]: d.get("name", "") async for d in db[collection].find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1})}

    names = {"topic": await names_of("topics", "topic_id"), "subject": await names_of("subjects", "subject_id"), "chapter": await names_of("chapters", "chapter_id")}
    total_chapters = await db.chapters.count_documents({})
    extras = perf.web_extras(attempts, meta, names)
    extras["full"] = perf.full_dashboard(attempts, meta, names, total_chapters)
    return perf.compute(attempts, meta, names), extras


async def _attempts(db, user_id: str) -> list:
    return [a async for a in db.test_attempts.find({"user_id": user_id}, {"_id": 0}).sort("submitted_at", -1).limit(MAX_ATTEMPTS)]


def _status(doc: Optional[dict]) -> str:
    if not doc:
        return "none"
    if doc.get("published") and doc.get("draft") and doc["draft"].get("generated_at") != doc["published"].get("generated_at"):
        return "draft_newer"
    if doc.get("published"):
        return "published"
    return "draft" if doc.get("draft") else "none"


class ConfigBody(BaseModel):
    api_key: Optional[str] = Field(None, max_length=200)
    model: Optional[str] = Field(None, max_length=60)


class GenerateBody(BaseModel):
    language: str = Field("English", max_length=30)


@router.get("")
async def overview(app: str, show_phones: bool = False):
    """Students with at least N realistic full mocks, newest first, with the state of their AI insights."""
    db = app_db(app)
    needed = await _needed(db)
    counts = await _realistic_counts(db)
    eligible = [u for u, c in counts.items() if c >= needed]
    latest = {r["_id"]: r["last"] async for r in db.test_attempts.aggregate(
        [{"$match": {"user_id": {"$in": eligible}, "test_type": "course"}}, {"$group": {"_id": "$user_id", "last": {"$max": "$submitted_at"}}}])}
    eligible.sort(key=lambda u: latest.get(u) or datetime.min, reverse=True)
    eligible = eligible[:200]
    users = {u["id"]: u async for u in db.users.find({"id": {"$in": eligible}}, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1})}
    docs = {d["user_id"]: d async for d in db.performance_ai.find({"user_id": {"$in": eligible}}, {"_id": 0})}
    rows = [{"user_id": u, "name": users.get(u, {}).get("full_name"), "whatsapp": users.get(u, {}).get("whatsapp_number"), "realistic_mocks": counts[u],
             "status": _status(docs.get(u)), "generated_at": (docs.get(u, {}).get("draft") or {}).get("generated_at"),
             "published_at": (docs.get(u, {}).get("published") or {}).get("published_at")} for u in eligible]
    sec = await _secret()
    return {"data": clean({"key_set": bool(sec["api_key"]), "model": sec["model"], "flag_on": await _flag_on(db), "needed": needed,
                           "published": await db.performance_ai.count_documents({"published": {"$exists": True}}), "users": rows}, show_phones)}


@router.put("/config")
async def save_config(app: str, body: ConfigBody, session: dict = Depends(require_admin_session)):
    """Save the Gemini key and/or model. The key is write-only. One key serves all apps."""
    upd: Dict[str, Any] = {}
    if body.api_key is not None and body.api_key.strip():
        upd["api_key"] = body.api_key.strip()
    if body.model is not None and body.model.strip():
        upd["model"] = body.model.strip()
    if not upd:
        raise HTTPException(status_code=422, detail="Nothing to save")
    upd["updated_at"] = datetime.utcnow()
    await panel().app_secrets.update_one({"_id": "gemini"}, {"$set": upd}, upsert=True)
    await audit("ai_config_saved", session["admin_id"], None, changed=[k for k in upd if k != "updated_at"])
    sec = await _secret()
    return {"data": {"key_set": bool(sec["api_key"]), "model": sec["model"]}}


@router.get("/models")
async def models(app: str):
    """The models the saved key can use, straight from Google, so the model name is never a guess."""
    try:
        return {"data": await list_models((await _secret())["api_key"])}
    except GeminiError as error:
        raise HTTPException(status_code=502, detail=str(error))


@router.delete("/config/key")
async def delete_key(app: str, session: dict = Depends(require_admin_session)):
    await panel().app_secrets.update_one({"_id": "gemini"}, {"$unset": {"api_key": ""}})
    await audit("ai_key_removed", session["admin_id"], None)
    return {"data": {"key_set": False}}


@router.get("/{user_id}/preview")
async def preview(app: str, user_id: str, show_phones: bool = False):
    """The student's dashboard numbers with the DRAFT AI insights, to check before publishing."""
    db = app_db(app)
    attempts = await _attempts(db, user_id)
    if not attempts:
        raise HTTPException(status_code=404, detail="No tests for this student")
    numbers, extras = await _numbers(db, attempts)
    doc = await db.performance_ai.find_one({"user_id": user_id}, {"_id": 0}) or {}
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "full_name": 1, "whatsapp_number": 1}) or {}
    return {"data": clean({"user": user, "numbers": numbers, "web": extras, "draft": doc.get("draft"), "published": doc.get("published"),
                           "status": _status(doc or None)}, show_phones)}


@router.post("/{user_id}/generate")
async def generate_one(app: str, user_id: str, body: GenerateBody, session: dict = Depends(require_admin_session)):
    """Creates a DRAFT only. Needs the performance_ai setting ON, the key saved and enough realistic mocks."""
    db = app_db(app)
    if not await _flag_on(db):
        raise HTTPException(status_code=403, detail="Turn on the performance_ai setting first.")
    sec = await _secret()
    if not sec["api_key"]:
        raise HTTPException(status_code=409, detail="Save the Gemini key first.")
    needed = await _needed(db)
    real = (await _realistic_counts(db, [user_id])).get(user_id, 0)
    if real < needed:
        raise HTTPException(status_code=409, detail=f"Only {real} realistic full mocks ({needed} needed)")
    numbers, extras = await _numbers(db, await _attempts(db, user_id))
    course = ((await db.courses.find_one({}, {"_id": 0, "name": 1})) or {}).get("name", "")
    try:
        out = await generate(anonymous_summary(numbers, extras, course), body.language, sec["api_key"], sec["model"])
    except GeminiError as error:
        raise HTTPException(status_code=502, detail=str(error))
    draft = {**out, "language": body.language, "model": sec["model"], "based_on_tests": numbers["overall"]["tests"], "generated_at": datetime.utcnow().isoformat() + "Z"}
    await edit_db(app).performance_ai.update_one({"user_id": user_id}, {"$set": {"user_id": user_id, "draft": draft}}, upsert=True)
    await audit("ai_generated", session["admin_id"], None, app=app, user_id=user_id, model=sec["model"])
    return {"data": draft}


@router.post("/{user_id}/publish")
async def publish(app: str, user_id: str, session: dict = Depends(require_admin_session)):
    db = app_db(app)
    if not await _flag_on(db):
        raise HTTPException(status_code=403, detail="Turn on the performance_ai setting first.")
    doc = await db.performance_ai.find_one({"user_id": user_id}, {"_id": 0, "draft": 1})
    if not doc or not doc.get("draft"):
        raise HTTPException(status_code=409, detail="Generate a draft first")
    pub = {**doc["draft"], "published_at": datetime.utcnow().isoformat() + "Z", "published_by": session["admin_id"]}
    await edit_db(app).performance_ai.update_one({"user_id": user_id}, {"$set": {"published": pub}})
    await audit("ai_published", session["admin_id"], None, app=app, user_id=user_id)
    return {"data": {"published_at": pub["published_at"]}}


@router.post("/{user_id}/unpublish")
async def unpublish(app: str, user_id: str, session: dict = Depends(require_admin_session)):
    r = await edit_db(app).performance_ai.update_one({"user_id": user_id}, {"$unset": {"published": ""}})
    await audit("ai_unpublished", session["admin_id"], None, app=app, user_id=user_id)
    return {"data": {"changed": r.modified_count}}
