"""All apps and one app's Overview. Only counts on indexed or small collections."""
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends

from app.admin.auth import IST, require_admin_session
from app.admin.db import APPS, SCHOOL_APPS, app_db
from app.admin.questions import load_snapshot
from app.admin.safe import clean

router = APIRouter(tags=["admin-overview"], dependencies=[Depends(require_admin_session)])
MS = 15000


def day_start(days_ago: int = 0) -> datetime:
    """12 midnight India time, `days_ago` days back, as naive UTC."""
    local = datetime.utcnow() + IST
    return local.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days_ago) - IST


async def _count(collection, query) -> int:
    return await collection.count_documents(query, maxTimeMS=MS)


async def _numbers(db) -> dict:
    today = day_start()
    active = await db.activity_logs.distinct("user_id", {"client_ts": {"$gte": today}}, maxTimeMS=MS)
    attempts = await _count(db.test_attempts, {"submitted_at": {"$gte": today}})
    for name in ("pyq_attempts", "dpp_attempts"):
        attempts += await _count(db[name], {"submitted_at": {"$gte": today}})
    reports = await db.question_reports.distinct("question_id", {"status": "open"})
    return {
        "users": await db.users.estimated_document_count(),
        "new_today": await _count(db.users, {"created_at": {"$gte": today}}),
        "active_today": len([u for u in active if u]),
        "tests_today": await _count(db.generated_tests, {"created_at": {"$gte": today}}),
        "failed_tests_today": await _count(db.generated_tests, {"created_at": {"$gte": today}, "generation_status": "failed"}),
        "attempts_today": attempts,
        "open_reports": len(reports),
        "open_tickets": await _count(db.support_tickets, {"status": "open"}),
    }


@router.get("/apps")
async def apps(with_school: bool = False):
    """with_school: also the 3 school apps, for the Payments page (Pro orders and refunds only)."""
    rows = [{"key": k, "name": v[0], "render_app": v[2]} for k, v in APPS.items()]
    if with_school:
        rows += [{"key": k, "name": v[0], "render_app": v[2], "school": True} for k, v in SCHOOL_APPS.items()]
    return {"data": rows}


@router.get("/all-apps")
async def all_apps():
    rows = []
    for key, (name, _, _) in APPS.items():  # one after another, to spare the server
        snapshot = load_snapshot(key)
        rows.append({"key": key, "name": name, **await _numbers(app_db(key)),
                     "questions": await app_db(key).questions.estimated_document_count(),
                     "question_problems": snapshot and snapshot["totals"]["with_problem"]})
    return {"data": rows}


@router.get("/apps/{app}/overview")
async def overview(app: str, show_phones: bool = False):
    db = app_db(app)
    chart = []
    for ago in range(6, -1, -1):
        span = {"$gte": day_start(ago), "$lt": day_start(ago - 1)}
        users = await db.activity_logs.distinct("user_id", {"client_ts": span}, maxTimeMS=MS)
        chart.append({"day": (day_start(ago) + IST).strftime("%a %d"), "users": len([u for u in users if u])})

    events = await db.activity_logs.find(
        {}, {"_id": 0, "name": 1, "screen": 1, "client_ts": 1, "user_id": 1, "category": 1}
    ).sort("client_ts", -1).limit(15).max_time_ms(MS).to_list(15)
    ids = [e["user_id"] for e in events if e.get("user_id")]
    users = {u["id"]: u async for u in db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1})}
    for e in events:
        user = users.get(e.get("user_id")) or {}
        e["user"] = user.get("full_name") or user.get("whatsapp_number") or "-"

    snapshot = load_snapshot(app)
    attention = {
        "no_answer": snapshot and snapshot["totals"]["problems"]["none"],
        "errors_last_hour": await _count(db.activity_logs, {
            "category": "error", "client_ts": {"$gte": datetime.utcnow() - timedelta(hours=1)}}),
    }
    return {"data": clean({**await _numbers(db), "chart": chart, "events": events, "attention": attention}, show_phones)}
