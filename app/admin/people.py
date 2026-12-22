"""Users, attempts and activity (view only)."""
import asyncio
import re
from datetime import datetime, timedelta
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from app.admin.auth import require_admin_session
from app.admin.db import app_db
from app.admin.safe import clean

router = APIRouter(prefix="/apps/{app}", tags=["admin-people"], dependencies=[Depends(require_admin_session)])
MS = 20000
KINDS = {"test": "test_attempts", "pyq": "pyq_attempts", "dpp": "dpp_attempts"}


async def names_for(db, ids) -> dict:
    found = db.users.find({"id": {"$in": list({i for i in ids if i})}}, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1})
    return {u["id"]: u.get("full_name") or u.get("whatsapp_number") or "-" async for u in found}


@router.get("/users")
async def users(app: str, search: str = "", page: int = Query(1, ge=1, le=5000), size: int = Query(20, ge=1, le=50), show_phones: bool = False):
    db = app_db(app)
    query = {}
    if search.strip():
        text = {"$regex": re.escape(search.strip()), "$options": "i"}
        query = {"$or": [{"full_name": text}, {"whatsapp_number": text}, {"email": text}]}
    total = await db.users.count_documents(query, maxTimeMS=MS)
    items = await db.users.find(query, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1, "plan": 1, "role": 1, "is_active": 1,
                                        "is_verified": 1, "created_at": 1}).sort("created_at", -1).skip((page - 1) * size).limit(size).to_list(size)
    return {"data": {"total": total, "items": clean(items, show_phones)}}


def attempt_row(kind: str, doc: dict) -> dict:
    return {
        "id": doc.get("id"), "kind": kind, "user_id": doc.get("user_id"),
        "name": doc.get("test_name") or doc.get("paper_title") or f"{doc.get('subject_name', '')} {doc.get('date', '')}".strip(),
        "status": doc.get("status") or ("submitted" if doc.get("submitted_at") else "unfinished"),
        "score": doc.get("score"), "max_score": doc.get("max_score"), "questions": doc.get("total_questions"),
        "seconds": doc.get("time_taken_seconds"), "at": doc.get("submitted_at") or doc.get("started_at"),
    }


async def attempts_of(db, kinds, query: dict, limit: int) -> list:
    async def one(kind):
        order = "submitted_at" if kind == "test" else "started_at"
        projection = {"_id": 0, "questions": 0, "answers": 0, "results": 0}
        docs = await db[KINDS[kind]].find(query, projection).sort(order, -1).limit(limit).max_time_ms(MS).to_list(limit)
        return [attempt_row(kind, d) for d in docs]

    rows = [row for group in await asyncio.gather(*(one(k) for k in kinds)) for row in group]
    return sorted(rows, key=lambda r: r["at"] or datetime.min, reverse=True)


@router.get("/attempts")
async def attempts(app: str, kind: Optional[str] = Query(None, pattern="^(test|pyq|dpp)$"), page: int = Query(1, ge=1, le=200),
                   size: int = Query(20, ge=1, le=50), show_phones: bool = False):
    db = app_db(app)
    kinds = [kind] if kind else list(KINDS)
    rows = (await attempts_of(db, kinds, {}, page * size))[(page - 1) * size: page * size]
    names = await names_for(db, [r["user_id"] for r in rows])
    for row in rows:
        row["user"] = names.get(row["user_id"], "(deleted user)")
    total = sum([await db[KINDS[k]].estimated_document_count() for k in kinds])
    return {"data": {"total": total, "items": clean(rows, show_phones)}}


@router.get("/users/{user_id}/profile")
async def profile(app: str, user_id: str, show_phones: bool = False):
    db = app_db(app)
    user = await db.users.find_one({"id": user_id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    mine = {"user_id": user_id}
    events = await db.activity_logs.find(mine, {"_id": 0, "name": 1, "screen": 1, "client_ts": 1, "category": 1, "app_version": 1, "platform": 1}
                                         ).sort("client_ts", -1).limit(100).max_time_ms(MS).to_list(100)
    devices = await db.activity_devices.find({"user_ids": user_id}, {"_id": 0}).limit(20).to_list(20)
    reports = await db.question_reports.find(mine, {"_id": 0}).sort("created_at", -1).limit(50).to_list(50)
    tickets = await db.support_tickets.find(mine, {"_id": 0}).sort("created_at", -1).limit(50).to_list(50)
    dates = await db.dpp_attempts.distinct("date", {"user_id": user_id, "status": "submitted"})
    return {"data": clean({
        "user": user, "attempts": await attempts_of(db, list(KINDS), mine, 50), "events": events, "devices": devices,
        "reports": reports, "tickets": tickets, "tests_generated": await db.generated_tests.count_documents(mine),
        "dpp_days": len(dates),
    }, show_phones)}


@router.get("/activity")
async def activity(app: str, days: int = Query(7, ge=1, le=30), show_phones: bool = False):
    db = app_db(app)
    since = {"client_ts": {"$gte": datetime.utcnow() - timedelta(days=days)}}

    async def top(field: str, extra: Optional[dict] = None):
        rows = await db.activity_logs.aggregate([
            {"$match": {**since, **(extra or {})}},
            {"$group": {"_id": f"${field}", "events": {"$sum": 1}, "users": {"$addToSet": "$user_id"}}},
            {"$sort": {"events": -1}}, {"$limit": 15},
        ], allowDiskUse=True, maxTimeMS=MS).to_list(15)
        return [{"name": str(r["_id"] or "(none)"), "events": r["events"], "users": len([u for u in r["users"] if u])} for r in rows]

    feed = await db.activity_logs.find({}, {"_id": 0, "name": 1, "screen": 1, "client_ts": 1, "user_id": 1, "category": 1, "app_version": 1,
                                            "platform": 1, "props": 1}).sort("client_ts", -1).limit(50).max_time_ms(MS).to_list(50)
    names = await names_for(db, [e.get("user_id") for e in feed])
    for event in feed:
        event["user"] = names.get(event.get("user_id"), "-")
    return {"data": clean({
        "screens": await top("screen", {"screen": {"$ne": None}}),
        "errors": await top("name", {"category": "error"}),
        "versions": await top("app_version"),
        "platforms": await top("platform"),
        "devices": await db.activity_devices.estimated_document_count(),
        "devices_never_signed_in": await db.activity_devices.count_documents({"$or": [{"user_ids": {"$size": 0}}, {"user_ids": {"$exists": False}}]}),
        "feed": feed,
    }, show_phones)}
