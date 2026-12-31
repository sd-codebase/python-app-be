"""
Previous-year question papers (pyq_papers, pyq_questions, pyq_paragraphs).

PYQ is a separate feature from the question bank: it never reads or writes the
bank collections (questions, paragraphs, set_tests, predefined_tests) or the
bank attempt collections. Attempts are stored in pyq_attempts, unlimited per
paper per user, each stored separately.
"""

import re
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, status
from app.routes.credits import review_locked, review_not_paid
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.utils.pyq_scoring import score_attempt
from app.utils.rate_limiter import limiter
from app.utils.school import is_school
from app.utils.subscriptions import require_pro
from app.utils.time_check import clamp_time_taken
from app.utils.unfinished_limit import ensure_can_start_new

router = APIRouter(prefix="/pyq", tags=["pyq"])

_VALID_ID = re.compile(r'^[a-zA-Z0-9_-]+$')

PAPER_LIST_FIELDS = {
    "_id": 0, "id": 1, "slug": 1, "title": 1, "title_en": 1, "exam_name": 1, "year": 1, "exam_date": 1,
    "shift": 1, "paper_no": 1, "booklet_set": 1, "duration_minutes": 1, "total_questions": 1,
    "scored_questions": 1, "max_score": 1, "languages": 1, "source.key_type": 1,
}


# ---------- helpers ----------

class AnswerItem(BaseModel):
    question_id: str
    answer: Optional[str] = None
    marked_for_review: Optional[bool] = None
    time_sec: Optional[int] = None


class SaveRequest(BaseModel):
    answers: List[AnswerItem] = []
    time_spent_sec: Optional[int] = None
    language: Optional[str] = None


def student_question(q: dict) -> dict:
    """A question as the student sees it during an attempt: no key, no accepted answers, no solution."""
    return {
        "question_id": q["id"],
        "q_no": q.get("q_no"),
        "printed_no": q.get("printed_no"),
        "section": q.get("section"),
        "subject_name": q.get("subject_name"),
        "type": q.get("type"),
        "question": q.get("question"),
        "options": q.get("options"),
        "question_en": q.get("question_en"),
        "options_en": q.get("options_en"),
        "has_integer_answer": bool(q.get("has_integer_answer")),
        "paragraph_id": q.get("paragraph_id"),
        "marks": q.get("marks"),
        "negative_marks": q.get("negative_marks"),
        "resources_directory": q.get("resources_directory"),
        "is_scored": bool(q.get("is_scored", True)),
        "is_answerable": q.get("is_answerable", True) is not False,
    }


def _remaining_seconds(attempt: dict) -> int:
    elapsed = (datetime.utcnow() - attempt["started_at"]).total_seconds()
    return max(int(attempt["duration_minutes"] * 60 - elapsed), 0)


async def _published_paper(db, slug: str) -> dict:
    paper = await db.pyq_papers.find_one({"slug": slug, "status": "published"}, {"_id": 0})
    if not paper:
        raise HTTPException(status_code=404, detail="Paper not found")
    return paper


async def _paper_questions(db, paper_id: str) -> List[dict]:
    return await db.pyq_questions.find({"paper_id": paper_id}, {"_id": 0}).sort("q_no", 1).to_list(length=None)


async def _paper_paragraphs(db, paper_id: str) -> List[dict]:
    docs = await db.pyq_paragraphs.find({"paper_id": paper_id}, {"_id": 0}).to_list(length=None)
    return [{"id": d["id"], "content": d.get("content"), "content_en": d.get("content_en")} for d in docs]


def _attempt_summary(a: dict) -> dict:
    answers = a.get("answers") or {}
    in_progress = a["status"] == "in_progress"
    return {
        "attempt_id": a["id"],
        "paper_id": a["paper_id"],
        "paper_slug": a["paper_slug"],
        "paper_title": a.get("paper_title"),
        "exam_name": a.get("exam_name"),
        "year": a.get("year"),
        "attempt_no": a["attempt_no"],
        "status": a["status"],
        "total_questions": a.get("total_questions"),
        "answered_count": sum(1 for v in answers.values() if (v or {}).get("answer") not in (None, "")),
        "duration_minutes": a["duration_minutes"],
        "remaining_seconds": _remaining_seconds(a) if in_progress else None,
        "started_at": a["started_at"],
        "submitted_at": a.get("submitted_at"),
        "time_spent_sec": a.get("time_spent_sec"),
        "score": a.get("score"),
        "max_score": a.get("max_score"),
        "percentage": a.get("percentage"),
        "correct_count": a.get("correct_count"),
        "wrong_count": a.get("wrong_count"),
        "unanswered": a.get("unanswered"),
        "not_counted": a.get("not_counted"),
    }


async def _attempt_payload(db, attempt: dict, paper: Optional[dict] = None) -> dict:
    paper = paper or await db.pyq_papers.find_one({"id": attempt["paper_id"]}, {"_id": 0}) or {}
    questions = await _paper_questions(db, attempt["paper_id"])
    answers = attempt.get("answers") or {}
    items = []
    for q in questions:
        item = student_question(q)
        saved = answers.get(q["id"]) or {}
        item["user_answer"] = saved.get("answer")
        item["marked_for_review"] = bool(saved.get("marked_for_review"))
        items.append(item)
    return {
        "attempt_id": attempt["id"],
        "paper_id": attempt["paper_id"],
        "paper_slug": attempt["paper_slug"],
        "paper_title": attempt.get("paper_title"),
        "title_en": paper.get("title_en"),
        "exam_name": attempt.get("exam_name"),
        "attempt_no": attempt["attempt_no"],
        "duration_minutes": attempt["duration_minutes"],
        "remaining_seconds": _remaining_seconds(attempt),
        "total_questions": attempt.get("total_questions"),
        "sections": paper.get("sections") or [],
        "languages": paper.get("languages") or [],
        "language": attempt.get("language"),
        "questions": items,
        "paragraphs": await _paper_paragraphs(db, attempt["paper_id"]),
        "started_at": attempt["started_at"],
    }


async def _own_attempt(db, attempt_id: str, user: dict) -> dict:
    attempt = await db.pyq_attempts.find_one({"id": attempt_id, "user_id": user["id"]}, {"_id": 0})
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt not found")
    return attempt


def _merge_answers(attempt: dict, request: SaveRequest, valid_ids: set) -> dict:
    answers = dict(attempt.get("answers") or {})
    for item in request.answers:
        if item.question_id not in valid_ids:
            continue
        prev = answers.get(item.question_id) or {}
        answers[item.question_id] = {
            "answer": item.answer if item.answer not in ("",) else None,
            "marked_for_review": item.marked_for_review if item.marked_for_review is not None else prev.get("marked_for_review", False),
            "time_sec": item.time_sec if item.time_sec is not None else prev.get("time_sec"),
        }
    return answers


# ---------- papers ----------

@router.get("/papers", response_model=APIResponse[List[Dict[str, Any]]])
async def list_papers(course_id: Optional[str] = None, current_user: dict = Depends(get_current_active_user)):
    """Published papers, newest first, with the user's attempt count and best score."""
    db = get_database()
    if is_school():
        # School model papers (सराव प्रश्नपत्रिका): no year; Paper 1 then Paper 2, in number order.
        # Std 1-8 asks for one standard's papers with course_id.
        query = {"status": "published"}
        if course_id:
            query["course_id"] = course_id
        papers = await db.pyq_papers.find(query, {**PAPER_LIST_FIELDS, "course_id": 1, "seq": 1}).to_list(length=None)
        papers.sort(key=lambda p: (p.get("paper_no") or 0, p.get("seq") or 0))
    else:
        papers = await db.pyq_papers.find({"status": "published"}, PAPER_LIST_FIELDS).to_list(length=None)
        papers.sort(key=lambda p: (-(p.get("year") or 0), _neg_text(p.get("exam_date")), str(p.get("shift") or ""), p.get("paper_no") or 0))

    stats: Dict[str, dict] = {}
    cursor = db.pyq_attempts.aggregate([
        {"$match": {"user_id": current_user["id"]}},
        {"$group": {
            "_id": "$paper_id",
            "attempts": {"$sum": {"$cond": [{"$eq": ["$status", "submitted"]}, 1, 0]}},
            "in_progress": {"$sum": {"$cond": [{"$eq": ["$status", "in_progress"]}, 1, 0]}},
            "best_score": {"$max": "$score"},
        }},
    ])
    async for row in cursor:
        stats[row["_id"]] = row

    result = []
    for p in papers:
        s = stats.get(p["id"], {})
        key_type = (p.pop("source", None) or {}).get("key_type")
        p["key_type"] = key_type
        p["attempt_count"] = s.get("attempts", 0)
        p["has_in_progress"] = s.get("in_progress", 0) > 0
        p["best_score"] = s.get("best_score")
        result.append(p)
    return {"data": result, "message": "Papers retrieved successfully"}


def _neg_text(value: Optional[str]) -> str:
    """Sort key that puts later dates first when used in an ascending sort."""
    if not value:
        return ""
    return "".join(chr(0x10FFFF - ord(c)) for c in str(value))


@router.get("/papers/{slug}", response_model=APIResponse[Dict[str, Any]])
async def get_paper(slug: str, current_user: dict = Depends(get_current_active_user)):
    """Paper details for the start screen, with the user's attempts on it."""
    db = get_database()
    paper = await _published_paper(db, slug)
    attempts = await db.pyq_attempts.find({"user_id": current_user["id"], "paper_id": paper["id"]}, {"_id": 0}).sort("attempt_no", -1).to_list(length=None)
    detail = {k: paper.get(k) for k in (
        "id", "slug", "title", "title_en", "exam_name", "year", "exam_date", "shift", "paper_no", "booklet_set",
        "duration_minutes", "languages", "sections", "total_questions", "scored_questions", "max_score",
        "scoring_info", "paper_notes", "notes")}
    detail["key_type"] = (paper.get("source") or {}).get("key_type")
    detail["attempts"] = [_attempt_summary(a) for a in attempts]
    return {"data": detail, "message": "Paper retrieved successfully"}


@router.post("/papers/{slug}/start", response_model=APIResponse[Dict[str, Any]], status_code=201)
async def start_attempt(slug: str, request: Request, current_user: dict = Depends(get_current_active_user)):
    """Start a new attempt. An unfinished attempt on the same paper is resumed instead (always allowed);
    a new one is refused while the user has MAX_UNFINISHED unfinished tests/papers."""
    db = get_database()
    paper = await _published_paper(db, slug)
    await require_pro(db, current_user, request)  # flag `subscriptions`: 403 pro_required for non-Pro users

    ongoing = await db.pyq_attempts.find_one({"user_id": current_user["id"], "paper_id": paper["id"], "status": "in_progress"}, {"_id": 0})
    if ongoing:
        return {"data": await _attempt_payload(db, ongoing, paper), "message": "Resuming existing attempt"}

    # A new attempt counts toward the same limit of unfinished tests/papers as generated tests
    await ensure_can_start_new(db, current_user["id"])

    # Credits (only when the `credits` setting is on for this user). Resuming above is free. Raises 402 if too few.
    from app.routes.credits import charge_generation, refund_generation
    charge_ref = str(uuid4())
    await charge_generation(db, current_user, request, "pyq", charge_ref)

    total = await db.pyq_questions.count_documents({"paper_id": paper["id"]})
    for _ in range(3):
        last = await db.pyq_attempts.find_one({"user_id": current_user["id"], "paper_id": paper["id"]}, {"attempt_no": 1}, sort=[("attempt_no", -1)])
        attempt = {
            "id": str(uuid4()),
            "user_id": current_user["id"],
            "paper_id": paper["id"],
            "paper_slug": paper["slug"],
            "paper_title": paper.get("title"),
            "exam_name": paper.get("exam_name"),
            "year": paper.get("year"),
            "attempt_no": (last["attempt_no"] if last else 0) + 1,
            "status": "in_progress",
            "duration_minutes": paper.get("duration_minutes") or 0,
            "total_questions": total,
            "answers": {},
            "language": None,
            "started_at": datetime.utcnow(),
            "submitted_at": None,
        }
        try:
            await db.pyq_attempts.insert_one(dict(attempt))
            return {"data": await _attempt_payload(db, attempt, paper), "message": "Attempt started successfully"}
        except DuplicateKeyError:
            continue
    await refund_generation(db, current_user["id"], charge_ref)
    raise HTTPException(status_code=409, detail="Could not start the attempt, please try again")


# ---------- attempts ----------

@router.get("/attempts", response_model=APIResponse[List[Dict[str, Any]]])
async def list_attempts(
    status_filter: Optional[str] = None,
    paper_slug: Optional[str] = None,
    skip: int = 0,
    limit: int = 20,
    current_user: dict = Depends(get_current_active_user),
):
    """The user's PYQ attempts, newest first. status_filter: in_progress | submitted."""
    db = get_database()
    query: Dict[str, Any] = {"user_id": current_user["id"]}
    if status_filter in ("in_progress", "submitted"):
        query["status"] = status_filter
    if paper_slug:
        query["paper_slug"] = paper_slug
    limit = max(1, min(limit, 100))
    cursor = db.pyq_attempts.find(query, {"_id": 0, "results": 0}).sort("started_at", -1).skip(max(skip, 0)).limit(limit)
    return {"data": [_attempt_summary(a) async for a in cursor], "message": "Attempts retrieved successfully"}


@router.get("/attempts/{attempt_id}", response_model=APIResponse[Dict[str, Any]])
async def get_attempt(attempt_id: str, current_user: dict = Depends(get_current_active_user)):
    """An unfinished attempt with the questions and the answers saved so far (resume)."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="This attempt has already been submitted")
    return {"data": await _attempt_payload(db, attempt), "message": "Attempt retrieved successfully"}


@router.put("/attempts/{attempt_id}/save", response_model=APIResponse[None])
async def save_attempt(attempt_id: str, request: SaveRequest, current_user: dict = Depends(get_current_active_user)):
    """Autosave progress."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="Cannot save a submitted attempt")
    valid_ids = {q["id"] async for q in db.pyq_questions.find({"paper_id": attempt["paper_id"]}, {"id": 1, "_id": 0})}
    update = {"answers": _merge_answers(attempt, request, valid_ids)}
    if request.time_spent_sec is not None:
        update["time_spent_sec"] = request.time_spent_sec
    if request.language:
        update["language"] = request.language
    await db.pyq_attempts.update_one({"id": attempt_id, "status": "in_progress"}, {"$set": update})
    return {"data": None, "message": "Progress saved successfully"}


@router.post("/attempts/{attempt_id}/submit", response_model=APIResponse[Dict[str, Any]])
async def submit_attempt(attempt_id: str, request: SaveRequest, current_user: dict = Depends(get_current_active_user)):
    """Submit and score on the server. Per-question marks come from the stored question data."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="This attempt has already been submitted")

    paper = await db.pyq_papers.find_one({"id": attempt["paper_id"]}, {"_id": 0}) or {}
    questions = await _paper_questions(db, attempt["paper_id"])
    answers = _merge_answers(attempt, request, {q["id"] for q in questions})
    outcome = score_attempt(paper, questions, {qid: (v or {}).get("answer") for qid, v in answers.items()})

    now = datetime.utcnow()
    time_spent = request.time_spent_sec if request.time_spent_sec is not None else int((now - attempt["started_at"]).total_seconds())
    # Same rule as tests: never negative or longer than the paper's time; a larger claim is cut and marked for the admin
    reported = time_spent
    time_spent, time_suspect = clamp_time_taken(time_spent, int(attempt.get("duration_minutes") or 0) * 60)
    update = {
        "answers": answers,
        "status": "submitted",
        "submitted_at": now,
        "time_spent_sec": time_spent,
        **({"time_spent_reported": reported, "time_suspect": True} if time_suspect else {}),
        "score": outcome["score"],
        "max_score": outcome["max_score"],
        "percentage": outcome["percentage"],
        "correct_count": outcome["correct_count"],
        "wrong_count": outcome["wrong_count"],
        "partial_count": outcome["partial_count"],
        "unanswered": outcome["unanswered"],
        "not_counted": outcome["not_counted"],
        "per_section": outcome["per_section"],
        "per_subject": outcome["per_subject"],
        "results": outcome["results"],
    }
    if request.language:
        update["language"] = request.language
    done = await db.pyq_attempts.update_one({"id": attempt_id, "status": "in_progress"}, {"$set": update})
    if done.modified_count == 0:
        raise HTTPException(status_code=400, detail="This attempt has already been submitted")

    summary = {k: outcome[k] for k in (
        "score", "max_score", "percentage", "correct_count", "wrong_count", "partial_count", "unanswered",
        "not_counted", "per_section", "per_subject")}
    summary.update({"attempt_id": attempt_id, "paper_slug": attempt["paper_slug"], "attempt_no": attempt["attempt_no"],
                    "total_questions": attempt.get("total_questions"), "time_spent_sec": time_spent})
    return {"data": summary, "message": "Attempt submitted successfully"}


@router.get("/attempts/{attempt_id}/review", response_model=APIResponse[Dict[str, Any]])
async def review_attempt(attempt_id: str, request: Request, current_user: dict = Depends(get_current_active_user)):
    """A submitted attempt with the correct answers, marks per question and the solutions (when present)."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "submitted":
        raise HTTPException(status_code=400, detail="This attempt has not been submitted")
    await require_pro(db, current_user, request)  # flag `subscriptions`: 403 pro_required for non-Pro users
    if await review_locked(db, current_user, request, "pyq", attempt_id):
        raise review_not_paid()
    questions = {q["id"]: q for q in await _paper_questions(db, attempt["paper_id"])}

    items = []
    for r in attempt.get("results") or []:
        q = questions.get(r["question_id"], {})
        item = student_question(q) if q else {"question_id": r["question_id"]}
        solutions = q.get("solutions") or []
        item.update({
            "user_answer": r.get("user_answer"),
            "correct_answer": r.get("correct_answer"),
            "marks_awarded": r.get("marks_awarded"),
            "status": r.get("status"),
            "solution": solutions[0] if solutions else None,
        })
        items.append(item)

    summary = _attempt_summary(attempt)
    summary.update({
        "partial_count": attempt.get("partial_count", 0),
        "per_section": attempt.get("per_section") or [],
        "per_subject": attempt.get("per_subject") or [],
        "language": attempt.get("language"),
        "questions": items,
        "paragraphs": await _paper_paragraphs(db, attempt["paper_id"]),
    })
    return {"data": summary, "message": "Attempt review retrieved successfully"}


@router.delete("/attempts/{attempt_id}", response_model=APIResponse[None])
async def discard_attempt(attempt_id: str, current_user: dict = Depends(get_current_active_user)):
    """Discard an unfinished attempt. Submitted attempts are kept."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="Only an unfinished attempt can be discarded")
    await db.pyq_attempts.delete_one({"id": attempt_id, "user_id": current_user["id"], "status": "in_progress"})
    return {"data": None, "message": "Attempt discarded"}
