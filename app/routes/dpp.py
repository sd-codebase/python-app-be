"""
Daily Practice Problems (dpp_sets, dpp_attempts).

dpp_sets holds one document per day-key (MMDD, 366 keys) per subject group with
10 question ids from the question bank. Only today's sets (India time) can be
attempted. An unfinished set can be resumed the same day; a submitted set can not
be attempted again. Attempts are stored with the full date (the keys repeat yearly).
"""

from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from pymongo.errors import DuplicateKeyError

from app.config import settings
from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.routes.feature_flags import flag_on
from app.utils.grading import score_question
from app.utils.pyq_scoring import _same_value

router = APIRouter(prefix="/dpp", tags=["dpp"])

IST = timezone(timedelta(hours=5, minutes=30))  # India has no daylight saving time


def ist_today() -> date:
    return datetime.now(IST).date()


# Marks per question in a DPP, the same as each course's existing Subject Test.
def _course() -> str:
    return settings.database_name


# Marks come only from the database: the course's active Subject Test in set_tests. There are no marks in
# this code. Change the marks in the admin panel (Subject Test); attempts already started keep their marks.


async def subject_test_marking(db) -> Optional[Dict[str, Any]]:
    """The marking sections of this course's active Subject Test, or None when it has no marks."""
    st = await db.set_tests.find_one(
        {"test_type": "subject", "is_active": {"$ne": False}},
        {"_id": 0, "sections": 1, "marks_per_question": 1, "negative_marks": 1, "scoring": 1},
    )
    if not st:
        return None
    sections = []
    for sec in st.get("sections") or [{}]:
        mpq = sec.get("marks_per_question", st.get("marks_per_question"))
        if mpq is None:
            continue
        sections.append({
            "marks": float(mpq),
            "negative": float(sec.get("negative_marks", st.get("negative_marks")) or 0),
            "scoring": sec.get("scoring", st.get("scoring")),
            "is_numerical": bool(sec.get("is_numerical", False)),
            "question_types": sec.get("question_types") or None,
        })
    return {"sections": sections} if sections else None


def _no_marks() -> HTTPException:
    return HTTPException(status_code=500, detail="This course has no Subject Test marks set")


def marking(question: dict, data: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Marks for one question: the Subject Test section it belongs to, picked the same way tests pick
    section questions (numerical or not, and the section's question types when it lists them)."""
    if not data:
        raise _no_marks()
    sections = data["sections"]
    qtype = question.get("type")
    numeric = bool(question.get("has_integer_answer"))
    typed = lambda s: not s["question_types"] or qtype in s["question_types"]
    sec = (
        next((s for s in sections if s["is_numerical"] == numeric and typed(s)), None)
        or next((s for s in sections if s["question_types"] and qtype in s["question_types"]), None)
        or next((s for s in sections if s["is_numerical"] == numeric), None)
        or sections[0]
    )
    return {"marks": sec["marks"], "negative": sec["negative"], "scoring": sec["scoring"]}


def _fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else str(x)


def marking_text(data: Optional[Dict[str, Any]]) -> str:
    """Marking shown on the "Ready to start" screen, e.g. "+4 / -1", from the same Subject Test."""
    if not data:
        return ""
    first = data["sections"][0]
    text = f"+{_fmt(first['marks'])} / " + (f"-{_fmt(first['negative'])}" if first["negative"] else "0")
    if any((s["marks"], s["negative"]) != (first["marks"], first["negative"]) for s in data["sections"]):
        text += " (varies by question type)"
    return text


def score_dpp_question(q: dict, user_answer: Optional[str]):
    """q is an attempt question snapshot: correct_answer, type, has_integer_answer, marks, negative, scoring."""
    if q.get("has_integer_answer") and not q.get("type") and user_answer not in (None, ""):
        if _same_value(user_answer, q["correct_answer"]):
            return float(q["marks"]), "correct"
        return -float(q["negative"]), "wrong"
    return score_question(user_answer, q["correct_answer"], q["marks"], q["negative"], q.get("type"),
                          q.get("has_integer_answer"), q.get("scoring"))


class AnswerItem(BaseModel):
    question_id: str
    user_answer: Optional[str] = None


class SaveRequest(BaseModel):
    answers: List[AnswerItem] = []
    time_spent_sec: Optional[int] = None


def _remaining_seconds(attempt: dict) -> int:
    elapsed = (datetime.utcnow() - attempt["started_at"]).total_seconds()
    return max(int(attempt["time_limit_minutes"] * 60 - elapsed), 0)


async def _ordered_sets(db, key: str, course_id: Optional[str] = None) -> List[dict]:
    query: Dict[str, Any] = {"key": key}
    if course_id:  # Std 1-8: one standard's sets
        query["course_id"] = course_id
    sets = await db.dpp_sets.find(query, {"_id": 0}).to_list(length=None)
    order: Dict[str, Any] = {}
    ids = [i for s in sets for i in (s.get("subject_ids") or [])[:1]]
    async for sub in db.subjects.find({"id": {"$in": ids}}, {"id": 1, "order_num": 1, "_id": 0}):
        order[sub["id"]] = sub.get("order_num")
    def sort_key(s):
        first = (s.get("subject_ids") or [None])[0]
        n = order.get(first)
        return (n if n is not None else 9999, s.get("subject_key") or "")
    return sorted(sets, key=sort_key)


async def _expire_stale(db, user_id: str, today: str):
    """Unfinished attempts from earlier days whose timer has run out can no longer be continued."""
    stale = db.dpp_attempts.find({"user_id": user_id, "status": "in_progress", "date": {"$ne": today}}, {"_id": 0, "id": 1, "started_at": 1, "time_limit_minutes": 1})
    async for a in stale:
        if _remaining_seconds(a) <= 0:
            await db.dpp_attempts.update_one({"id": a["id"], "status": "in_progress"}, {"$set": {"status": "expired"}})


def _attempt_summary(a: dict) -> dict:
    in_progress = a["status"] == "in_progress"
    answers = [q for q in a.get("questions", []) if q.get("user_answer") not in (None, "")]
    return {
        "attempt_id": a["id"],
        "date": a["date"],
        "subject_key": a["subject_key"],
        "subject_name": a.get("subject_name"),
        "subject_name_en": a.get("subject_name_en"),
        "status": a["status"],
        "total_questions": a["total_questions"],
        "answered_count": len(answers),
        "time_limit_minutes": a["time_limit_minutes"],
        "remaining_seconds": _remaining_seconds(a) if in_progress else None,
        "started_at": a["started_at"],
        "submitted_at": a.get("submitted_at"),
        "score": a.get("score"),
        "max_score": a.get("max_score"),
        "percentage": a.get("percentage"),
        "correct_count": a.get("correct_count"),
        "wrong_count": a.get("wrong_count"),
        "unanswered": a.get("unanswered"),
        "time_spent_sec": a.get("time_spent_sec"),
    }


async def _bank_questions(db, ids: List[str]) -> Dict[str, dict]:
    docs = await db.questions.find({"id": {"$in": ids}}, {"_id": 0}).to_list(length=None)
    return {d["id"]: d for d in docs}


async def _paragraphs(db, questions: List[dict]) -> List[dict]:
    pids = list({q["paragraph_id"] for q in questions if q.get("paragraph_id")})
    if not pids:
        return []
    docs = await db.paragraphs.find({"id": {"$in": pids}}, {"_id": 0, "id": 1, "content": 1}).to_list(length=None)
    return [{"id": d["id"], "content": d.get("content")} for d in docs]


async def _attempt_payload(db, attempt: dict) -> dict:
    bank = await _bank_questions(db, [q["question_id"] for q in attempt["questions"]])
    items = []
    for q in attempt["questions"]:
        full = bank.get(q["question_id"], {})
        items.append({
            "question_id": q["question_id"],
            "question": full.get("question", ""),
            "options": full.get("options"),
            "has_integer_answer": bool(q.get("has_integer_answer")),
            "type": full.get("type"),
            "paragraph_id": full.get("paragraph_id"),
            "marks": q["marks"],
            "negative_marks": q["negative"],
            "user_answer": q.get("user_answer"),
        })
    summary = _attempt_summary(attempt)
    summary.update({"questions": items, "paragraphs": await _paragraphs(db, list(bank.values()))})
    return summary


async def _own_attempt(db, attempt_id: str, user: dict) -> dict:
    attempt = await db.dpp_attempts.find_one({"id": attempt_id, "user_id": user["id"]}, {"_id": 0})
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt not found")
    return attempt


def _usable(attempt: dict, today: str) -> bool:
    return attempt["date"] == today or _remaining_seconds(attempt) > 0


# ---------- today ----------

@router.get("/today", response_model=APIResponse[Dict[str, Any]])
async def get_today(course_id: Optional[str] = None, current_user: dict = Depends(get_current_active_user)):
    """Today's practice sets (India time) with the user's status on each. Std 1-8 passes course_id for one standard."""
    db = get_database()
    today = ist_today()
    today_s = today.isoformat()
    await _expire_stale(db, current_user["id"], today_s)

    sets = await _ordered_sets(db, today.strftime("%m%d"), course_id)
    done_today = set()  # sets finished at least once today (a retake in progress still counts as done)
    attempts = {}
    async for a in db.dpp_attempts.find({"user_id": current_user["id"], "date": today_s, "status": {"$in": ["in_progress", "submitted"]}}, {"_id": 0}).sort("attempt_no", 1):
        attempts[a["subject_key"]] = a  # a later attempt replaces an earlier one: the latest attempt is the one shown
        if a["status"] == "submitted":
            done_today.add(a["subject_key"])
    data_marks = await subject_test_marking(db)
    items = []
    for s in sets:
        a = attempts.get(s["subject_key"])
        item = {
            "subject_key": s["subject_key"],
            "subject_name": s.get("subject_name"),
            "subject_name_en": s.get("subject_name_en"),
            "question_count": len(s.get("question_ids") or []),
            "time_limit_minutes": s.get("time_limit_minutes"),
            "marking": marking_text(data_marks),
            "status": a["status"] if a else "not_started",
            "attempt_id": a["id"] if a else None,
            "done_today": s["subject_key"] in done_today,
        }
        if a:
            item.update({k: v for k, v in _attempt_summary(a).items() if k in ("answered_count", "remaining_seconds", "score", "max_score", "correct_count", "wrong_count", "unanswered")})
        items.append(item)
    return {"data": {"date": today_s, "key": today.strftime("%m%d"), "sets": items}, "message": "Today's practice retrieved successfully"}


@router.post("/sets/{subject_key}/start", response_model=APIResponse[Dict[str, Any]], status_code=201)
async def start_set(subject_key: str, request: Request, current_user: dict = Depends(get_current_active_user)):
    """Start today's set for a subject, or resume it. A submitted set can be attempted again the same day (until 11:59 pm India time)
    when the `dpt_reattempt` setting is on for the user; each attempt is kept and the latest one is the one shown."""
    db = get_database()
    today = ist_today()
    today_s = today.isoformat()
    await _expire_stale(db, current_user["id"], today_s)

    dpp = await db.dpp_sets.find_one({"key": today.strftime("%m%d"), "subject_key": subject_key}, {"_id": 0})
    if not dpp:
        raise HTTPException(status_code=404, detail="No practice set for this subject today")

    existing = await db.dpp_attempts.find_one({"user_id": current_user["id"], "date": today_s, "subject_key": subject_key}, {"_id": 0}, sort=[("attempt_no", -1)])
    attempt_no = 1
    if existing:
        if existing["status"] == "submitted":
            if not await flag_on(db, "dpt_reattempt", current_user, request.headers.get("x-app-version"), (request.headers.get("x-app-platform") or "").lower() or None):
                raise HTTPException(status_code=409, detail="Today's set is already submitted")
            attempt_no = int(existing.get("attempt_no") or 1) + 1
        if existing["status"] == "in_progress":
            return {"data": await _attempt_payload(db, existing), "message": "Resuming existing attempt"}

    bank = await _bank_questions(db, dpp["question_ids"])
    data_marks = await subject_test_marking(db)
    if not data_marks:
        raise _no_marks()
    snapshot = []
    for qid in dpp["question_ids"]:
        q = bank.get(qid)
        if not q:
            continue  # deactivated or missing question: skip it instead of failing the set
        m = marking(q, data_marks)
        snapshot.append({
            "question_id": qid,
            "correct_answer": q.get("answer") or "",
            "type": q.get("type"),
            "has_integer_answer": bool(q.get("has_integer_answer")),
            "marks": m["marks"],
            "negative": m["negative"],
            "scoring": m["scoring"],
            "user_answer": None,
        })
    if not snapshot:
        raise HTTPException(status_code=404, detail="No practice set for this subject today")

    # The time limit comes only from the set's data (fix the data if it is missing), never a default here
    if not dpp.get("time_limit_minutes"):
        raise HTTPException(status_code=500, detail="This daily practice has no time limit set")
    attempt = {
        "id": str(uuid4()),
        "user_id": current_user["id"],
        "date": today_s,
        "attempt_no": attempt_no,
        "key": today.strftime("%m%d"),
        "subject_key": subject_key,
        "subject_name": dpp.get("subject_name"),
        "subject_name_en": dpp.get("subject_name_en"),
        "time_limit_minutes": dpp["time_limit_minutes"],
        "total_questions": len(snapshot),
        "questions": snapshot,
        "status": "in_progress",
        "started_at": datetime.utcnow(),
        "submitted_at": None,
    }
    try:
        await db.dpp_attempts.insert_one(dict(attempt))
    except DuplicateKeyError:
        raise HTTPException(status_code=409, detail="Today's set was already started")
    return {"data": await _attempt_payload(db, attempt), "message": "Attempt started successfully"}


# ---------- attempts ----------

@router.get("/attempts", response_model=APIResponse[List[Dict[str, Any]]])
async def list_attempts(status_filter: Optional[str] = None, skip: int = 0, limit: int = 20, current_user: dict = Depends(get_current_active_user)):
    """The user's DPP attempts, newest first. status_filter: in_progress | submitted. Unfinished ones are only today's."""
    db = get_database()
    today_s = ist_today().isoformat()
    await _expire_stale(db, current_user["id"], today_s)
    query: Dict[str, Any] = {"user_id": current_user["id"], "status": {"$in": ["in_progress", "submitted"]}}
    if status_filter in ("in_progress", "submitted"):
        query["status"] = status_filter
    limit = max(1, min(limit, 100))
    # Only each question's answer is read (for answered_count); the summary returns no questions
    cursor = db.dpp_attempts.find(query, {"_id": 0, "questions.question_id": 0, "questions.correct_answer": 0}).sort("started_at", -1).skip(max(skip, 0)).limit(limit)
    result = []
    async for a in cursor:
        result.append(_attempt_summary(a))
    return {"data": result, "message": "Attempts retrieved successfully"}


@router.get("/attempts/{attempt_id}", response_model=APIResponse[Dict[str, Any]])
async def get_attempt(attempt_id: str, current_user: dict = Depends(get_current_active_user)):
    """Resume an unfinished attempt."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] == "submitted":
        raise HTTPException(status_code=400, detail="This attempt has already been submitted")
    if attempt["status"] != "in_progress" or not _usable(attempt, ist_today().isoformat()):
        raise HTTPException(status_code=410, detail="This set has expired")
    return {"data": await _attempt_payload(db, attempt), "message": "Attempt retrieved successfully"}


def _apply_answers(attempt: dict, request: SaveRequest) -> List[dict]:
    given = {a.question_id: a.user_answer for a in request.answers}
    questions = []
    for q in attempt["questions"]:
        if q["question_id"] in given:
            v = given[q["question_id"]]
            q["user_answer"] = v if v not in ("",) else None
        questions.append(q)
    return questions


@router.put("/attempts/{attempt_id}/save", response_model=APIResponse[None])
async def save_attempt(attempt_id: str, request: SaveRequest, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "in_progress":
        raise HTTPException(status_code=400, detail="Cannot save this attempt")
    if not _usable(attempt, ist_today().isoformat()):
        raise HTTPException(status_code=410, detail="This set has expired")
    await db.dpp_attempts.update_one({"id": attempt_id, "status": "in_progress"}, {"$set": {"questions": _apply_answers(attempt, request)}})
    return {"data": None, "message": "Progress saved successfully"}


@router.post("/attempts/{attempt_id}/submit", response_model=APIResponse[Dict[str, Any]])
async def submit_attempt(attempt_id: str, request: SaveRequest, current_user: dict = Depends(get_current_active_user)):
    """Submit and score on the server. Allowed on the same day, or while the set's timer is still running."""
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] == "submitted":
        raise HTTPException(status_code=400, detail="This attempt has already been submitted")
    if attempt["status"] != "in_progress" or not _usable(attempt, ist_today().isoformat()):
        raise HTTPException(status_code=410, detail="This set has expired")

    questions = _apply_answers(attempt, request)
    score = 0.0
    correct = wrong = 0
    for q in questions:
        marks, status = score_dpp_question(q, q.get("user_answer"))
        q["marks_awarded"] = marks
        q["status"] = status
        score += marks
        if status in ("correct",):
            correct += 1
        elif status in ("wrong",):
            wrong += 1
    total = len(questions)
    max_score = sum(q["marks"] for q in questions)
    now = datetime.utcnow()
    limit_s = int(attempt.get("time_limit_minutes") or 0) * 60
    spent = request.time_spent_sec if request.time_spent_sec is not None else int((now - attempt["started_at"]).total_seconds())
    spent = max(0, min(spent, limit_s)) if limit_s else max(0, spent)
    update = {
        "time_spent_sec": spent,
        "questions": questions,
        "status": "submitted",
        "submitted_at": datetime.utcnow(),
        "score": round(score, 2),
        "max_score": max_score,
        "percentage": round(score / max_score * 100, 2) if max_score > 0 else 0.0,
        "correct_count": correct,
        "wrong_count": wrong,
        "unanswered": sum(1 for q in questions if q["status"] == "unanswered"),
    }
    done = await db.dpp_attempts.update_one({"id": attempt_id, "status": "in_progress"}, {"$set": update})
    if done.modified_count == 0:
        raise HTTPException(status_code=400, detail="This attempt has already been submitted")
    attempt.update(update)
    return {"data": _attempt_summary(attempt), "message": "Attempt submitted successfully"}


@router.get("/attempts/{attempt_id}/review", response_model=APIResponse[Dict[str, Any]])
async def review_attempt(attempt_id: str, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    attempt = await _own_attempt(db, attempt_id, current_user)
    if attempt["status"] != "submitted":
        raise HTTPException(status_code=400, detail="This attempt has not been submitted")
    bank = await _bank_questions(db, [q["question_id"] for q in attempt["questions"]])
    items = []
    for q in attempt["questions"]:
        full = bank.get(q["question_id"], {})
        solutions = full.get("solutions") or []
        items.append({
            "question_id": q["question_id"],
            "question": full.get("question", ""),
            "options": full.get("options"),
            "type": full.get("type"),
            "has_integer_answer": bool(q.get("has_integer_answer")),
            "paragraph_id": full.get("paragraph_id"),
            "user_answer": q.get("user_answer"),
            "correct_answer": q.get("correct_answer"),
            "marks_awarded": q.get("marks_awarded"),
            "status": q.get("status"),
            "solution": solutions[0] if solutions else None,
        })
    summary = _attempt_summary(attempt)
    summary.update({"questions": items, "paragraphs": await _paragraphs(db, list(bank.values()))})
    return {"data": summary, "message": "Attempt review retrieved successfully"}


# ---------- streak ----------

def compute_streak(days: set, today: date) -> Dict[str, Any]:
    """days: set of date objects on which at least one set was submitted."""
    cur = 0
    d = today if today in days else today - timedelta(days=1)
    while d in days:
        cur += 1
        d -= timedelta(days=1)
    best = run = 0
    prev = None
    for d in sorted(days):
        run = run + 1 if prev and (d - prev).days == 1 else 1
        best = max(best, run)
        prev = d
    monday = today - timedelta(days=today.weekday())
    week = []
    for i in range(7):
        d = monday + timedelta(days=i)
        if d > today:
            state = "upcoming"
        elif d in days:
            state = "done"
        elif d == today:
            state = "today"
        else:
            state = "missed"
        week.append({"date": d.isoformat(), "state": state})
    return {"current": cur, "best": best, "submitted_today": today in days, "week": week}


@router.get("/streak", response_model=APIResponse[Dict[str, Any]])
async def get_streak(current_user: dict = Depends(get_current_active_user)):
    """Streak: a day counts when at least one DPP set was submitted that day (India time)."""
    db = get_database()
    today = ist_today()
    raw = await db.dpp_attempts.distinct("date", {"user_id": current_user["id"], "status": "submitted"})
    days = {date.fromisoformat(s) for s in raw}
    data = compute_streak(days, today)
    data["date"] = today.isoformat()
    return {"data": data, "message": "Streak retrieved successfully"}
