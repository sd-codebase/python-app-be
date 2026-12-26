"""QVerify: the internal question-verification app (TestFlight only, dev team).

Reviewers go through bank questions (`questions`) and previous-year paper questions
(`pyq_questions`) and mark each one ok / flag / revisit. The question itself is shown by the
existing renderer (/api/public/render/...); these routes only add what the renderer never sends
(answer key, AI note, PYQ notes, active / scored state) and save the reviews.

Writes only `question_reviews`, `verify_batches` and `verify_snapshots`. Never writes
`questions`, `pyq_questions` or `pyq_papers`: applying a key decision is a separate admin step.

Off unless VERIFY_KEY is set in .env AND feature flag `qverify` is enabled in this database
(otherwise every route answers 404). Each call sends X-Verify-Key and X-Reviewer (the name
picked on the phone; the PIN never leaves the phone).
"""
import hmac
import re
import time
from datetime import datetime, timedelta
from typing import Dict, List, Literal, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.config import settings
from app.database import get_database
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/verify", tags=["verify"])

BATCH_SIZE = 50
BATCH_HOURS = 24
SNAPSHOT_HOURS = 24
_ID = re.compile(r"^[a-zA-Z0-9_-]{1,100}$")
_IMG = re.compile(r"\{\{img_")

PROBLEMS = {
    # not rendering
    "render_question", "render_options", "render_solution", "render_passage", "render_raw",
    # image
    "image_hand_drawn", "image_missing", "image_blurry", "image_watermark", "image_wrong",
    # content
    "wrong_key", "solution_mismatch", "typo", "wrong_option_count", "wrong_tags", "duplicate",
    "out_of_syllabus", "translation", "other",
    # status
    "should_be_inactive", "should_be_active", "should_be_unscored",
}

Source = Literal["bank", "pyq"]


# ---------- access ----------

_flag_cache = {"at": None, "on": False}  # at=None: not read yet (monotonic() can start near 0)
_indexes_done = False


async def _flag_on(db) -> bool:
    if _flag_cache["at"] is not None and time.monotonic() - _flag_cache["at"] < 30:
        return _flag_cache["on"]
    doc = await db.feature_flags.find_one({"key": "qverify"}, {"_id": 0, "enabled": 1})
    _flag_cache.update(at=time.monotonic(), on=bool(doc and doc.get("enabled")))
    return _flag_cache["on"]


async def _ensure_indexes(db):
    global _indexes_done
    if _indexes_done:
        return
    await db.question_reviews.create_index([("question_id", 1), ("source", 1)], unique=True)
    await db.question_reviews.create_index([("reviewer", 1), ("status", 1)])
    await db.question_reviews.create_index([("status", 1), ("source", 1)])
    await db.question_reviews.create_index([("source", 1), ("paper_id", 1)])
    await db.verify_batches.create_index("id", unique=True)
    await db.verify_batches.create_index([("reviewer", 1), ("done", 1), ("claimed_at", -1)])
    _indexes_done = True


async def verify_access(request: Request) -> str:
    """Returns the reviewer name. 404 while the feature is off, 401 for a wrong key."""
    if not settings.verify_key:
        raise HTTPException(status_code=404, detail="Not Found")
    db = get_database()
    if not await _flag_on(db):
        raise HTTPException(status_code=404, detail="Not Found")
    key = request.headers.get("x-verify-key", "")
    if not hmac.compare_digest(key.encode(), settings.verify_key.encode()):
        raise HTTPException(status_code=401, detail="Wrong verify key")
    reviewer = (request.headers.get("x-reviewer") or "").strip()
    if not 1 <= len(reviewer) <= 40:
        raise HTTPException(status_code=400, detail="X-Reviewer header missing")
    await _ensure_indexes(db)
    return reviewer


def _check_id(value: str):
    if not _ID.match(value or ""):
        raise HTTPException(status_code=400, detail="Invalid id")


def _now():
    return datetime.utcnow()


# ---------- counts ----------

async def _build_snapshot(db) -> dict:
    dispute = {"extra.solution_meta.dispute": {"$exists": True}, "extra.solution_meta.dispute.resolved": {"$ne": True}}
    bank_total = await db.questions.estimated_document_count()
    bank_active = await db.questions.count_documents({"is_active": True})
    bank_key = await db.questions.count_documents(dispute)
    papers = [p["id"] async for p in db.pyq_papers.find({"status": "published"}, {"_id": 0, "id": 1})]
    in_papers = {"paper_id": {"$in": papers}}
    pyq_total = await db.pyq_questions.count_documents(in_papers) if papers else 0
    pyq_unscored = await db.pyq_questions.count_documents({**in_papers, "is_scored": False}) if papers else 0
    pyq_key = await db.pyq_questions.count_documents({**in_papers, **dispute}) if papers else 0
    return {
        "_id": "counts",
        "built_at": _now(),
        "bank": {"total": bank_total, "active": bank_active, "inactive": bank_total - bank_active, "key_differs": bank_key},
        "pyq": {"papers": len(papers), "questions": pyq_total, "unscored": pyq_unscored, "key_differs": pyq_key},
    }


@router.get("/summary")
@limiter.limit("60/minute")
async def summary(request: Request, refresh: bool = False, reviewer: str = Depends(verify_access)):
    """Course card: counts from a saved snapshot (rebuilt at most once a day), plus live review counts."""
    db = get_database()
    snap = await db.verify_snapshots.find_one({"_id": "counts"})
    if refresh or not snap or snap["built_at"] < _now() - timedelta(hours=SNAPSHOT_HOURS):
        snap = await _build_snapshot(db)
        await db.verify_snapshots.replace_one({"_id": "counts"}, snap, upsert=True)
    reviewed = {"bank": {}, "pyq": {}}
    async for row in db.question_reviews.aggregate([{"$group": {"_id": {"s": "$source", "st": "$status"}, "n": {"$sum": 1}}}]):
        reviewed.setdefault(row["_id"]["s"], {})[row["_id"]["st"]] = row["n"]
    my_revisit = await db.question_reviews.count_documents({"reviewer": reviewer, "status": "revisit"})
    return {
        "data": {
            "database": settings.database_name,
            "built_at": snap["built_at"].isoformat() + "Z",
            "bank": snap["bank"],
            "pyq": snap["pyq"],
            "reviewed": reviewed,
            "my_revisit": my_revisit,
        },
        "message": "ok",
    }


# ---------- papers ----------

@router.get("/papers")
@limiter.limit("60/minute")
async def papers(request: Request, reviewer: str = Depends(verify_access)):
    """Published papers (the renderer shows only those), newest first, with review progress."""
    db = get_database()
    done = {}
    async for row in db.question_reviews.aggregate([
        {"$match": {"source": "pyq"}},
        {"$group": {"_id": "$paper_id", "n": {"$sum": 1}, "flag": {"$sum": {"$cond": [{"$eq": ["$status", "flag"]}, 1, 0]}}}},
    ]):
        done[row["_id"]] = {"reviewed": row["n"], "flagged": row["flag"]}
    out = []
    fields = {"_id": 0, "id": 1, "title": 1, "exam_name": 1, "year": 1, "total_questions": 1,
              "has_known_issues": 1, "known_issues": 1}
    async for p in db.pyq_papers.find({"status": "published"}, fields).sort([("year", -1), ("title", 1)]):
        p["known_issues"] = p.get("known_issues") or []
        p["has_known_issues"] = bool(p.get("has_known_issues") or p["known_issues"])
        p.update(done.get(p["id"], {"reviewed": 0, "flagged": 0}))
        out.append(p)
    return {"data": out, "message": "ok"}


@router.get("/subjects")
@limiter.limit("60/minute")
async def subjects(request: Request, reviewer: str = Depends(verify_access)):
    db = get_database()
    subs = [s async for s in db.subjects.find({}, {"_id": 0, "id": 1, "name": 1, "course_id": 1})]
    course_ids = list({s["course_id"] for s in subs if s.get("course_id")})
    courses = {c["id"]: c.get("name") or "" async for c in db.courses.find({"id": {"$in": course_ids}}, {"_id": 0, "id": 1, "name": 1})}
    # A subject name repeats across courses (Std 1-8 has "English" in every standard): label it with its course.
    counts: Dict[str, int] = {}
    for s in subs:
        counts[s["name"]] = counts.get(s["name"], 0) + 1
    out = []
    for s in subs:
        course = courses.get(s.get("course_id") or "", "")
        label = f"{course} · {s['name']}" if course and counts[s["name"]] > 1 else s["name"]
        out.append({"id": s["id"], "name": s["name"], "course": course, "label": label})
    out.sort(key=lambda x: (x["course"], x["name"]))
    return {"data": out, "message": "ok"}


# ---------- batches ----------

class BatchRequest(BaseModel):
    source: Source
    paper_id: Optional[str] = None
    subject_id: Optional[str] = None


def _batch_out(b: dict) -> dict:
    return {
        "id": b["id"], "source": b["source"], "paper_id": b.get("paper_id"), "subject_id": b.get("subject_id"),
        "ids": b["ids"], "position": b.get("position", 0), "expires_at": b["expires_at"].isoformat() + "Z",
        "done": b.get("done", False), "label": b.get("label"),
    }


async def _claimed_by_others(db, reviewer: str, source: str) -> dict:
    """question id -> (reviewer, expires_at) for open batches of other reviewers."""
    ids: dict = {}
    async for b in db.verify_batches.find(
        {"source": source, "done": False, "expires_at": {"$gt": _now()}, "reviewer": {"$ne": reviewer}},
        {"_id": 0, "ids": 1, "reviewer": 1, "expires_at": 1},
    ):
        for i in b["ids"]:
            ids[i] = (b.get("reviewer"), b["expires_at"])
    return ids


def _reserved_info(taken: dict, free_ids: List[str]) -> Optional[dict]:
    """Who holds the unreviewed questions we could not hand out."""
    held = [taken[i] for i in free_ids if i in taken]
    if not held:
        return None
    by = sorted({r for r, _ in held if r})
    until = max(e for _, e in held)
    return {"count": len(held), "by": by, "until": until.isoformat() + "Z"}


async def _reviewed_among(db, source: str, ids: List[str]) -> set:
    rows = db.question_reviews.find({"source": source, "question_id": {"$in": ids}}, {"_id": 0, "question_id": 1})
    return {r["question_id"] async for r in rows}


@router.post("/batches")
@limiter.limit("30/minute")
async def claim_batch(request: Request, body: BatchRequest, reviewer: str = Depends(verify_access)):
    """Continue the reviewer's open batch for the same choice, or claim the next 50 unreviewed questions."""
    db = get_database()
    match = {"reviewer": reviewer, "source": body.source, "done": False, "expires_at": {"$gt": _now()}}
    if body.paper_id:
        _check_id(body.paper_id)
        match["paper_id"] = body.paper_id
    if body.subject_id:
        _check_id(body.subject_id)
        match["subject_id"] = body.subject_id
    open_batch = await db.verify_batches.find_one(match, {"_id": 0}, sort=[("claimed_at", -1)])
    if open_batch:
        return {"data": _batch_out(open_batch), "message": "ok"}

    taken = await _claimed_by_others(db, reviewer, body.source)
    picked: List[str] = []
    label = None
    if body.source == "pyq":
        if not body.paper_id:
            raise HTTPException(status_code=400, detail="paper_id is required for pyq")
        paper = await db.pyq_papers.find_one({"id": body.paper_id, "status": "published"}, {"_id": 0, "title": 1})
        if not paper:
            raise HTTPException(status_code=404, detail="Paper not found")
        label = paper.get("title")
        all_ids = [q["id"] async for q in db.pyq_questions.find({"paper_id": body.paper_id}, {"_id": 0, "id": 1}).sort("q_no", 1)]
        reviewed = await _reviewed_among(db, "pyq", all_ids)
        unreviewed = [i for i in all_ids if i not in reviewed]
        picked = [i for i in unreviewed if i not in taken][:BATCH_SIZE]
    else:
        query = {}
        if body.subject_id:
            query["subject_id"] = body.subject_id
            subj = await db.subjects.find_one({"id": body.subject_id}, {"_id": 0, "name": 1, "course_id": 1})
            if subj and subj.get("course_id"):
                crs = await db.courses.find_one({"id": subj["course_id"]}, {"_id": 0, "name": 1})
                if crs and crs.get("name") and await db.subjects.count_documents({"name": subj["name"]}) > 1:
                    subj["name"] = f"{crs['name']} · {subj['name']}"
            label = subj.get("name") if subj else None
        unreviewed = []
        last_id = ""
        while len(picked) < BATCH_SIZE:
            chunk = [q["id"] async for q in db.questions.find(
                {**query, "id": {"$gt": last_id}}, {"_id": 0, "id": 1}).sort("id", 1).limit(500)]
            if not chunk:
                break
            last_id = chunk[-1]
            reviewed = await _reviewed_among(db, "bank", chunk)
            fresh = [i for i in chunk if i not in reviewed]
            unreviewed += [i for i in fresh if i in taken]
            picked += [i for i in fresh if i not in taken]
        picked = picked[:BATCH_SIZE]
        label = label or "Question bank"

    if not picked:
        reserved = _reserved_info(taken, unreviewed)
        if reserved:
            return {"data": None, "message": "The rest is reserved by other reviewers", "reserved": reserved}
        return {"data": None, "message": "Everything here is reviewed"}
    now = _now()
    batch = {
        "id": str(uuid4()), "reviewer": reviewer, "source": body.source, "paper_id": body.paper_id,
        "subject_id": body.subject_id, "label": label, "ids": picked, "position": 0,
        "claimed_at": now, "expires_at": now + timedelta(hours=BATCH_HOURS), "done": False,
    }
    await db.verify_batches.insert_one(dict(batch))
    return {"data": _batch_out(batch), "message": "ok"}


@router.get("/batches/current")
@limiter.limit("120/minute")
async def current_batch(request: Request, reviewer: str = Depends(verify_access)):
    """The reviewer's latest open batch (used when the app is reopened)."""
    db = get_database()
    b = await db.verify_batches.find_one(
        {"reviewer": reviewer, "done": False, "expires_at": {"$gt": _now()}}, {"_id": 0}, sort=[("claimed_at", -1)])
    return {"data": _batch_out(b) if b else None, "message": "ok"}


class PositionRequest(BaseModel):
    position: int = Field(..., ge=0, le=BATCH_SIZE)


@router.post("/batches/{batch_id}/position")
@limiter.limit("300/minute")
async def move_batch(request: Request, batch_id: str, body: PositionRequest, reviewer: str = Depends(verify_access)):
    _check_id(batch_id)
    db = get_database()
    b = await db.verify_batches.find_one({"id": batch_id, "reviewer": reviewer}, {"_id": 0, "ids": 1})
    if not b:
        raise HTTPException(status_code=404, detail="Batch not found")
    done = body.position >= len(b["ids"])
    await db.verify_batches.update_one({"id": batch_id}, {"$set": {"position": body.position, "done": done}})
    return {"data": {"position": body.position, "done": done}, "message": "ok"}


# ---------- one question ----------

def _meta(doc: dict) -> dict:
    m = (doc.get("extra") or {}).get("solution_meta") or {}
    d = m.get("dispute") or None
    return {
        "model": m.get("model"), "confidence": m.get("confidence"), "answer_checked": m.get("answer_checked"),
        "note": m.get("note"), "no_key": bool(m.get("no_key")), "model_answer": m.get("model_answer"),
        "copied_from": m.get("copied_from"), "date": str(m["date"]) if m.get("date") else None,
        "dispute": {"model_answer": d.get("model_answer"), "key": d.get("key"), "issue": d.get("issue"),
                    "resolved": bool(d.get("resolved"))} if d else None,
    }


def _has_image(doc: dict) -> bool:
    parts = [doc.get("question") or ""] + [str(v) for v in (doc.get("options") or {}).values()]
    parts += [str(s) for s in (doc.get("solutions") or [])]
    return any(_IMG.search(p) for p in parts)


async def _review_of(db, source: str, question_id: str):
    r = await db.question_reviews.find_one({"source": source, "question_id": question_id}, {"_id": 0, "history": 0})
    if r:
        for k in ("reviewed_at", "created_at"):
            if isinstance(r.get(k), datetime):
                r[k] = r[k].isoformat() + "Z"
        sc = r.get("second_check")
        if sc and isinstance(sc.get("at"), datetime):
            sc["at"] = sc["at"].isoformat() + "Z"
    return r


@router.get("/items/{source}/{question_id}")
@limiter.limit("300/minute")
async def item(request: Request, source: Source, question_id: str, reviewer: str = Depends(verify_access)):
    """Everything the reviewer sees next to the rendered question."""
    _check_id(question_id)
    db = get_database()
    reports = await db.question_reports.count_documents({"question_id": question_id, "status": "open"})
    if source == "bank":
        q = await db.questions.find_one({"id": question_id}, {"_id": 0})
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")
        names = {}
        for coll, key in (("subjects", "subject_id"), ("chapters", "chapter_id"), ("topics", "topic_id")):
            if q.get(key):
                doc = await db[coll].find_one({"id": q[key]}, {"_id": 0, "name": 1})
                names[coll[:-1]] = doc.get("name") if doc else None
        data = {
            "source": "bank", "id": q["id"], "render_kind": "test",
            "is_active": bool(q.get("is_active", True)), "verified_in_app": bool(q.get("verified_in_app")),
            "answer": q.get("answer"), "has_integer_answer": bool(q.get("has_integer_answer")),
            "option_keys": list((q.get("options") or {}).keys()), "pyo": q.get("pyo"), "level": q.get("level"),
            "names": names, "merged_from": (q.get("extra") or {}).get("merged_from"),
            "has_question_en": bool(q.get("question_en")),
        }
    else:
        q = await db.pyq_questions.find_one({"id": question_id}, {"_id": 0})
        if not q:
            raise HTTPException(status_code=404, detail="Question not found")
        paper = await db.pyq_papers.find_one({"id": q.get("paper_id")}, {"_id": 0}) or {}
        data = {
            "source": "pyq", "id": q["id"], "render_kind": "pyq",
            "paper": {"id": paper.get("id"), "title": paper.get("title"), "status": paper.get("status"),
                      "known_issues": paper.get("known_issues") or [], "paper_notes": paper.get("paper_notes"),
                      "scoring_info": paper.get("scoring_info") or []},
            "q_no": q.get("q_no"), "section": q.get("section"), "subject_name": q.get("subject_name"),
            "answer": q.get("answer"), "accepted_answers": q.get("accepted_answers"), "answer_range": q.get("answer_range"),
            "has_integer_answer": bool(q.get("has_integer_answer")), "option_keys": list((q.get("options") or {}).keys()),
            "is_scored": bool(q.get("is_scored", True)), "unscored_reason": q.get("unscored_reason"),
            "transcription_note": q.get("transcription_note") or None, "marks": q.get("marks"),
            "negative_marks": q.get("negative_marks"), "needs_images": bool(q.get("needs_images")),
            "has_question_en": bool(q.get("question_en")),
        }
    data.update({
        "meta": _meta(q), "has_image": _has_image(q), "open_reports": reports,
        "review": await _review_of(db, source, question_id),
    })
    return {"data": data, "message": "ok"}


# ---------- reviews ----------

class ReviewRequest(BaseModel):
    client_id: str = Field(..., min_length=8, max_length=64)
    source: Source
    question_id: str = Field(..., min_length=1, max_length=100)
    status: Literal["ok", "flag", "revisit"]
    problems: List[str] = Field(default_factory=list, max_length=30)
    note: Optional[str] = Field(None, max_length=2000)
    key_decision: Optional[Literal["key_right", "model_right", "both_wrong", "not_sure"]] = None
    image_type: Optional[Literal["original", "hand_drawn", "cant_tell"]] = None
    batch_id: Optional[str] = None
    position: Optional[int] = Field(None, ge=0, le=BATCH_SIZE)
    app_version: Optional[str] = Field(None, max_length=20)


_STATE = ("status", "problems", "note", "key_decision", "image_type", "reviewer", "reviewed_at", "client_id")


@router.post("/reviews")
@limiter.limit("300/minute")
async def save_review(request: Request, body: ReviewRequest, reviewer: str = Depends(verify_access)):
    """Saves one tap. Same client_id twice = saved once (the phone retries after a lost connection)."""
    _check_id(body.question_id)
    bad = [p for p in body.problems if p not in PROBLEMS]
    if bad:
        raise HTTPException(status_code=400, detail=f"Unknown problems: {', '.join(bad)}")
    if body.status == "flag" and not body.problems and not body.note:
        raise HTTPException(status_code=400, detail="A flag needs a reason or a note")
    db = get_database()
    old = await db.question_reviews.find_one({"source": body.source, "question_id": body.question_id}, {"_id": 0})
    if old and old.get("client_id") == body.client_id:
        return {"data": {"saved": True, "repeat": True}, "message": "ok"}

    coll = db.questions if body.source == "bank" else db.pyq_questions
    q = await coll.find_one({"id": body.question_id}, {"_id": 0, "answer": 1, "is_active": 1, "is_scored": 1,
                                                       "paper_id": 1, "extra.solution_meta": 1, "extra.merged_from": 1})
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
    meta = _meta(q)
    now = _now()
    state = {
        "status": body.status, "problems": sorted(set(body.problems)), "note": (body.note or "").strip() or None,
        "key_decision": body.key_decision, "image_type": body.image_type, "reviewer": reviewer,
        "reviewed_at": now, "client_id": body.client_id,
    }
    doc_set = {
        **state, "app_version": body.app_version, "paper_id": q.get("paper_id"),
        "snapshot": {"answer": q.get("answer"), "is_active": q.get("is_active"), "is_scored": q.get("is_scored"),
                     "model_answer": (meta["dispute"] or {}).get("model_answer") or meta["model_answer"]},
        "copies": [m for m in [((q.get("extra") or {}).get("merged_from")), meta["copied_from"]] if m],
    }
    update = {"$set": doc_set, "$setOnInsert": {"created_at": now}}
    if old:
        update["$push"] = {"history": {k: old.get(k) for k in _STATE}}
        if old.get("status") != body.status or old.get("problems") != state["problems"]:
            update["$unset"] = {"second_check": ""}
    await db.question_reviews.update_one({"source": body.source, "question_id": body.question_id}, update, upsert=True)

    if body.batch_id and body.position is not None:
        b = await db.verify_batches.find_one({"id": body.batch_id, "reviewer": reviewer}, {"_id": 0, "ids": 1})
        if b:
            pos = min(body.position + 1, len(b["ids"]))
            await db.verify_batches.update_one({"id": body.batch_id}, {"$max": {"position": pos},
                                                                      "$set": {"done": pos >= len(b["ids"])}})
    return {"data": {"saved": True, "repeat": False}, "message": "ok"}


class UndoRequest(BaseModel):
    source: Source
    question_id: str = Field(..., min_length=1, max_length=100)


@router.post("/reviews/undo")
@limiter.limit("120/minute")
async def undo_review(request: Request, body: UndoRequest, reviewer: str = Depends(verify_access)):
    """Puts back the previous state of the reviewer's own review (or removes a first review)."""
    _check_id(body.question_id)
    db = get_database()
    key = {"source": body.source, "question_id": body.question_id}
    r = await db.question_reviews.find_one(key, {"_id": 0})
    if not r or r.get("reviewer") != reviewer:
        raise HTTPException(status_code=404, detail="No review of yours to undo")
    history = r.get("history") or []
    if not history:
        await db.question_reviews.delete_one(key)
    else:
        prev = history[-1]
        await db.question_reviews.update_one(key, {"$set": {k: prev.get(k) for k in _STATE}, "$pop": {"history": 1}})
    return {"data": {"undone": True}, "message": "ok"}


def _row(r: dict) -> dict:
    out = {k: r.get(k) for k in ("source", "question_id", "paper_id", "status", "problems", "note", "key_decision",
                                  "image_type", "reviewer", "second_check")}
    out["reviewed_at"] = r["reviewed_at"].isoformat() + "Z" if isinstance(r.get("reviewed_at"), datetime) else None
    sc = out.get("second_check")
    if sc and isinstance(sc.get("at"), datetime):
        out["second_check"] = {**sc, "at": sc["at"].isoformat() + "Z"}
    return out


@router.get("/revisit")
@limiter.limit("60/minute")
async def revisit(request: Request, reviewer: str = Depends(verify_access)):
    db = get_database()
    rows = db.question_reviews.find({"reviewer": reviewer, "status": "revisit"}, {"_id": 0, "history": 0}).sort("reviewed_at", 1).limit(500)
    return {"data": [_row(r) async for r in rows], "message": "ok"}


@router.get("/flagged")
@limiter.limit("60/minute")
async def flagged(request: Request, mine: bool = False, unchecked: bool = False,
                  limit: int = Query(200, ge=1, le=500), reviewer: str = Depends(verify_access)):
    db = get_database()
    match = {"status": "flag"}
    if mine:
        match["reviewer"] = reviewer
    if unchecked:
        match["second_check"] = {"$exists": False}
    rows = db.question_reviews.find(match, {"_id": 0, "history": 0}).sort("reviewed_at", -1).limit(limit)
    return {"data": [_row(r) async for r in rows], "message": "ok"}


class SecondCheckRequest(BaseModel):
    source: Source
    result: Literal["confirmed", "not_an_issue"]


@router.post("/flagged/{question_id}/second-check")
@limiter.limit("120/minute")
async def second_check(request: Request, question_id: str, body: SecondCheckRequest, reviewer: str = Depends(verify_access)):
    _check_id(question_id)
    db = get_database()
    key = {"source": body.source, "question_id": question_id, "status": "flag"}
    r = await db.question_reviews.find_one(key, {"_id": 0, "reviewer": 1})
    if not r:
        raise HTTPException(status_code=404, detail="Flag not found")
    if r.get("reviewer") == reviewer:
        raise HTTPException(status_code=400, detail="Someone else must check your flag")
    await db.question_reviews.update_one(key, {"$set": {"second_check": {"by": reviewer, "at": _now(), "result": body.result}}})
    return {"data": {"saved": True}, "message": "ok"}


@router.get("/key-decisions")
@limiter.limit("30/minute")
async def key_decisions(request: Request, limit: int = Query(500, ge=1, le=2000), reviewer: str = Depends(verify_access)):
    """Saved answer-key decisions, for an admin to read. Nothing here changes `answer`."""
    db = get_database()
    rows = db.question_reviews.find({"key_decision": {"$in": ["model_right", "both_wrong"]}, "key_applied": {"$exists": False}},
                                    {"_id": 0, "history": 0}).sort("reviewed_at", -1).limit(limit)
    out = []
    async for r in rows:
        row = _row(r)
        row["snapshot"] = r.get("snapshot")
        out.append(row)
    return {"data": out, "message": "ok"}


@router.get("/me")
@limiter.limit("60/minute")
async def me(request: Request, reviewer: str = Depends(verify_access)):
    db = get_database()
    today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    counts = {}
    async for row in db.question_reviews.aggregate([{"$match": {"reviewer": reviewer}},
                                                    {"$group": {"_id": "$status", "n": {"$sum": 1}}}]):
        counts[row["_id"]] = row["n"]
    today_n = await db.question_reviews.count_documents({"reviewer": reviewer, "reviewed_at": {"$gte": today}})
    return {"data": {"reviewer": reviewer, "total": counts, "today": today_n}, "message": "ok"}
