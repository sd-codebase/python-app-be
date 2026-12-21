"""Summaries of tests, previous-year papers and daily practice (view only)."""
from fastapi import APIRouter, Depends

from app.admin.auth import require_admin_session
from app.admin.db import app_db
from app.admin.safe import clean

router = APIRouter(prefix="/apps/{app}", tags=["admin-content"], dependencies=[Depends(require_admin_session)])
MS = 30000


async def _grouped(collection, key: dict) -> list:
    return await collection.aggregate([{"$group": {"_id": key, "count": {"$sum": 1}}}], allowDiskUse=True, maxTimeMS=MS).to_list(None)


@router.get("/test-pool")
async def test_pool(app: str):
    """Ready-made tests left to hand out, per format."""
    rows = {}
    for g in await _grouped(app_db(app).test_pool, {"name": "$set_test_name", "type": "$test_type", "ref": "$reference_name", "status": "$status"}):
        i = g["_id"]
        row = rows.setdefault((i.get("name"), i.get("ref")), {"format": i.get("name"), "test_type": i.get("type"), "reference": i.get("ref"), "total": 0})
        row[str(i.get("status"))] = g["count"]
        row["total"] += g["count"]
    return {"data": sorted(rows.values(), key=lambda r: (str(r["format"]), str(r["reference"])))}


@router.get("/pyq")
async def pyq(app: str):
    db = app_db(app)
    questions = {g["_id"]: g["count"] for g in await _grouped(db.pyq_questions, "$paper_id")}
    attempts = {g["_id"]: g["count"] for g in await _grouped(db.pyq_attempts, "$paper_id")}
    papers = await db.pyq_papers.find({}, {"_id": 0}).limit(2000).to_list(2000)
    for paper in papers:
        paper["questions_stored"] = questions.get(paper.get("id"), 0)
        paper["attempts"] = attempts.get(paper.get("id"), 0)
        expected = paper.get("total_questions")
        paper["incomplete"] = not paper["questions_stored"] or bool(expected and paper["questions_stored"] < expected)
    papers.sort(key=lambda p: (-(p.get("year") or 0), str(p.get("title"))))
    return {"data": clean(papers)}


@router.get("/dpp")
async def dpp(app: str):
    db = app_db(app)
    subjects = await db.dpp_sets.aggregate([
        {"$group": {"_id": "$subject_key", "subject": {"$first": "$subject_name"}, "sets": {"$sum": 1}, "dates": {"$addToSet": "$key"},
                    "shortest": {"$min": {"$size": {"$ifNull": ["$question_ids", []]}}},
                    "longest": {"$max": {"$size": {"$ifNull": ["$question_ids", []]}}}}},
    ], allowDiskUse=True, maxTimeMS=MS).to_list(None)
    for s in subjects:
        s["subject_key"] = s.pop("_id")
        s["calendar_days"] = len(s.pop("dates"))
        s["missing_days"] = max(0, 366 - s["calendar_days"])
    days = await db.dpp_attempts.aggregate([
        {"$group": {"_id": "$date", "started": {"$sum": 1}, "submitted": {"$sum": {"$cond": [{"$eq": ["$status", "submitted"]}, 1, 0]}},
                    "users": {"$addToSet": "$user_id"}}},
        {"$sort": {"_id": -1}}, {"$limit": 30},
    ], maxTimeMS=MS).to_list(30)
    return {"data": {"subjects": sorted(subjects, key=lambda s: str(s["subject"])),
                     "days": [{"date": d["_id"], "started": d["started"], "submitted": d["submitted"], "users": len(d["users"])} for d in days]}}
