"""Question health. One pass over the question bank, saved to disk and shown with its time."""
import json
import re
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from app.admin.auth import audit, require_admin_session
from app.admin.config import SNAPSHOT_DIR
from app.admin.db import APPS, app_db, edit_db, heavy
from app.admin.safe import clean

router = APIRouter(prefix="/apps/{app}/questions", tags=["admin-questions"])

_answer = {"$trim": {"input": {"$toString": {"$ifNull": ["$answer", ""]}}}}
_options = {"$cond": [{"$eq": [{"$type": "$options"}, "object"]}, {"$objectToArray": "$options"}, []]}
_choice = {"$and": [
    {"$ne": ["$has_integer_answer", True]},
    {"$not": [{"$regexMatch": {"input": {"$ifNull": ["$type", ""]}, "regex": "Subjective|Integer|Numerical"}}]},
]}
_dispute = {"$ifNull": ["$extra.solution_meta.dispute", None]}

LABELS = {
    "none": "No answer",
    "inactive": "Inactive",
    "nosol": "No solution",
    "opts": "Missing or empty options",
    "badkey": "Answer not among options",
    "disp": "Disputed or no key",
    "rev": "Marked for review",
    "unverified": "Not verified in app",
    "outside": "Outside NCERT",
    "link": "Broken topic link",
    "rep": "Reported by students",
}


def rules(topic_ids: list, reported_ids: list) -> dict:
    """Each problem as an aggregation expression, so counts and lists use the same definition."""
    return {
        "none": {"$eq": [_answer, ""]},
        "inactive": {"$eq": ["$is_active", False]},
        "nosol": {"$in": [{"$ifNull": ["$solutions", []]}, [[], [""], [None]]]},
        "opts": {"$and": [_choice, {"$or": [
            {"$lt": [{"$size": _options}, 2]},
            {"$in": ["", {"$map": {"input": _options, "in": {"$toString": "$$this.v"}}}]},
        ]}]},
        "badkey": {"$and": [_choice, {"$ne": [_answer, ""]}, {"$gt": [{"$size": _options}, 0]}, {"$gt": [{"$size": {"$setDifference": [
            {"$map": {"input": {"$split": [{"$toLower": _answer}, ","]}, "in": {"$trim": {"input": "$$this"}}}},
            {"$map": {"input": _options, "in": {"$toLower": "$$this.k"}}},
        ]}}, 0]}]},
        "disp": {"$or": [
            {"$and": [{"$ne": [_dispute, None]}, {"$ne": ["$extra.solution_meta.dispute.resolved", True]}]},
            {"$eq": ["$extra.solution_meta.no_key", True]},
        ]},
        "rev": {"$eq": ["$is_marked_for_review", True]},
        "unverified": {"$ne": ["$verified_in_app", True]},
        "outside": {"$eq": ["$outside_ncert", True]},
        "link": {"$not": [{"$in": ["$topic_id", topic_ids]}]},
        "rep": {"$in": ["$id", reported_ids]},
    }


# "Not verified" and "outside NCERT" are facts to browse, not faults
NOT_A_FAULT = {"unverified", "outside"}


async def _rules_for(db) -> dict:
    topics = await db.topics.distinct("id")
    reported = await db.question_reports.distinct("question_id", {"status": "open"})
    return rules(topics, reported)


def _file(app: str):
    return SNAPSHOT_DIR / f"{app}.json"


def load_snapshot(app: str):
    path = _file(app)
    return json.loads(path.read_text()) if path.exists() else None


async def build_snapshot(db) -> dict:
    checks = await _rules_for(db)
    flags = {name: {"$cond": [expr, 1, 0]} for name, expr in checks.items()}
    faults = [expr for name, expr in checks.items() if name not in NOT_A_FAULT and name != "inactive"]
    group = {name: {"$sum": f"${name}"} for name in [*checks, "faulty", "total"]}
    pipeline = [
        {"$project": {"_id": 0, "subject_id": 1, "chapter_id": 1, "topic_id": 1, **flags,
                      "faulty": {"$cond": [{"$or": faults}, 1, 0]}, "total": {"$literal": 1}}},
        {"$group": {"_id": {"s": "$subject_id", "c": "$chapter_id", "t": "$topic_id"}, **group}},
    ]
    groups = await db.questions.aggregate(pipeline, allowDiskUse=True, maxTimeMS=240000).to_list(None)

    names = {}
    for collection in ("subjects", "chapters", "topics"):
        async for doc in db[collection].find({}, {"_id": 0, "id": 1, "name": 1}):
            names[doc["id"]] = doc["name"]

    def add(node, row):
        node["total"] += row["total"]
        node["inactive"] += row["inactive"]
        node["no_solution"] += row["nosol"]
        node["faulty"] += row["faulty"]

    def node(key):
        return {"id": key, "name": names.get(key, "(missing)"), "total": 0, "inactive": 0,
                "no_solution": 0, "faulty": 0, "children": {}}

    tree = {}
    for row in groups:
        ids = row["_id"]
        level = tree
        for key in (ids.get("s"), ids.get("c"), ids.get("t")):
            entry = level.setdefault(str(key), node(key))
            add(entry, row)
            level = entry["children"]

    def listed(level):
        out = sorted(level.values(), key=lambda n: n["name"])
        for n in out:
            n["children"] = listed(n["children"]) or None
        return out

    total = sum(r["total"] for r in groups)
    inactive = sum(r["inactive"] for r in groups)
    return {
        "counted_at": datetime.utcnow().isoformat() + "Z",
        "totals": {"all": total, "active": total - inactive, "inactive": inactive,
                   "with_problem": sum(r["faulty"] for r in groups),
                   "problems": {name: sum(r[name] for r in groups) for name in checks}},
        "tree": listed(tree),
    }


@router.get("/summary", dependencies=[Depends(require_admin_session)])
async def summary(app: str):
    app_db(app)
    return {"data": {"labels": LABELS, "snapshot": load_snapshot(app)}}


@router.post("/refresh")
async def refresh(app: str, request: Request, session: dict = Depends(require_admin_session)):
    db = app_db(app)
    if heavy.locked():
        raise HTTPException(status_code=409, detail="Another count is running. Try again when it finishes.")
    async with heavy:
        snapshot = await build_snapshot(db)
    SNAPSHOT_DIR.mkdir(mode=0o700, exist_ok=True)
    _file(app).write_text(json.dumps(snapshot))
    await audit("question_count", session["admin_id"], request, app=APPS[app][0])
    return {"data": {"labels": LABELS, "snapshot": snapshot}}


def _plain(text) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(text or ""))).strip()


@router.get("", dependencies=[Depends(require_admin_session)])
async def question_list(app: str, problem: str = Query(...), page: int = Query(1, ge=1, le=2000), size: int = Query(20, ge=1, le=50)):
    db = app_db(app)
    if problem not in LABELS:
        raise HTTPException(status_code=422, detail="Unknown problem list")
    checks = await _rules_for(db)
    async with heavy:
        rows = await db.questions.aggregate([
            {"$match": {"$expr": checks[problem]}},
            {"$skip": (page - 1) * size},
            {"$limit": size},
            {"$project": {"_id": 0, "id": 1, "question": 1, "answer": 1, "subject_id": 1, "chapter_id": 1, "is_active": 1}},
        ], maxTimeMS=60000).to_list(size)
    ids = [r.get("subject_id") for r in rows] + [r.get("chapter_id") for r in rows]
    names = {}
    for collection in ("subjects", "chapters"):
        async for doc in db[collection].find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1}):
            names[doc["id"]] = doc["name"]
    return {"data": [{
        "id": r["id"], "text": _plain(r.get("question"))[:160], "answer": r.get("answer"),
        "subject": names.get(r.get("subject_id"), "(missing)"), "chapter": names.get(r.get("chapter_id"), "(missing)"),
        "active": r.get("is_active") is not False,
    } for r in rows]}


@router.get("/{question_id}", dependencies=[Depends(require_admin_session)])
async def question_detail(app: str, question_id: str):
    db = app_db(app)
    question = await db.questions.find_one({"id": question_id})
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")
    reports = await db.question_reports.find({"question_id": question_id}, {"_id": 0}).to_list(50)
    return {"data": clean({"question": question, "reports": reports}, show_phones=True)}


@router.post("/{question_id}/active")
async def set_active(app: str, question_id: str, request: Request, active: bool = Query(...), session: dict = Depends(require_admin_session)):
    """Take a question out of new tests, or put it back."""
    db = edit_db(app)
    before = await db.questions.find_one({"id": question_id}, {"_id": 0, "is_active": 1})
    if before is None:
        raise HTTPException(status_code=404, detail="Question not found")
    await db.questions.update_one({"id": question_id}, {"$set": {"is_active": active, "updated_at": datetime.utcnow()}})
    await audit("change", session["admin_id"], request, app=APPS[app][0], question_id=question_id,
                before=before.get("is_active"), after=active)
    return {"data": {"is_active": active}}
