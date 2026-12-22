"""Question reports: students flag a problem with a question while reviewing an attempt;
admins review the reports grouped by question and mark them resolved or dismissed.

Fixing the question content itself is done in the existing data tools, not here.
"""
from datetime import datetime
from typing import List
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.question_report import CreateQuestionReportRequest, MyReportedQuestion, QuestionReportResponse, ReportStatus
from app.models.response import APIResponse
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/question-reports", tags=["question-reports"])


def _report_response(doc: dict) -> dict:
    return QuestionReportResponse(**doc).model_dump()


async def _find_attempt_question(db, kind: str, attempt_id: str, question_id: str, user_id: str):
    """The user's own attempt and the question inside it, normalised to the fields a report stores."""
    if kind == "test":
        attempt = await db.test_attempts.find_one(
            {"id": attempt_id, "user_id": user_id},
            {"_id": 0, "id": 1, "test_id": 1, "test_name": 1, "questions": 1},
        )
        if not attempt:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found")
        question = next((q for q in attempt.get("questions", []) if q.get("question_id") == question_id), None)
    elif kind == "dpp":
        a = await db.dpp_attempts.find_one({"id": attempt_id, "user_id": user_id}, {"_id": 0})
        if not a:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found")
        attempt = {"id": a["id"], "test_id": a["id"], "test_name": f"Daily Practice - {a.get('subject_name') or ''}".strip(" -")}
        question = next((q for q in a.get("questions", []) if q.get("question_id") == question_id), None)
    else:  # pyq
        a = await db.pyq_attempts.find_one({"id": attempt_id, "user_id": user_id}, {"_id": 0})
        if not a:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found")
        attempt = {"id": a["id"], "test_id": a["id"], "test_name": a.get("paper_title")}
        q = await db.pyq_questions.find_one({"id": question_id, "paper_id": a.get("paper_id")}, {"_id": 0})
        question = None
        if q:
            ua = (a.get("answers") or {}).get(question_id)
            question = {"user_answer": ua if isinstance(ua, (str, type(None))) else str(ua), "correct_answer": q.get("answer"),
                        "has_integer_answer": bool(q.get("has_integer_answer")), "type": q.get("type")}
    if not question:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Question not found in this attempt")
    return attempt, question


@router.post("", response_model=APIResponse[QuestionReportResponse], status_code=201)
@limiter.limit("20/minute")
async def create_report(
    request: Request,
    data: CreateQuestionReportRequest,
    current_user: dict = Depends(get_current_active_user),
):
    """Report a problem with a question from one of the user's own attempts.

    One open report per user per question; reporting again while it is open returns 409.
    """
    db = get_database()

    attempt, question = await _find_attempt_question(db, data.kind, data.attempt_id, data.question_id, current_user["id"])

    existing = await db.question_reports.find_one(
        {"question_id": data.question_id, "user_id": current_user["id"], "status": ReportStatus.OPEN.value}
    )
    if existing:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="You have already reported this question")

    now = datetime.utcnow()
    comment = (data.comment or "").strip() or None
    doc = {
        "id": str(uuid4()),
        "question_id": data.question_id,
        "attempt_id": attempt["id"],
        "test_id": attempt["test_id"],
        "test_name": attempt.get("test_name"),
        "kind": data.kind,
        "user_id": current_user["id"],
        "reason": data.reason.value,
        "comment": comment,
        # Snapshot of what the user saw, so admins can judge the report later
        "user_answer": question.get("user_answer"),
        "correct_answer": question.get("correct_answer"),
        "has_integer_answer": bool(question.get("has_integer_answer")),
        "type": question.get("type"),
        "status": ReportStatus.OPEN.value,
        "admin_note": None,
        "resolved_by": None,
        "resolved_at": None,
        "created_at": now,
        "updated_at": now,
    }
    await db.question_reports.insert_one(doc)

    return {"data": _report_response(doc), "message": "Question reported"}


@router.get("/mine", response_model=APIResponse[List[MyReportedQuestion]])
async def my_reports(
    attempt_id: str = Query(..., min_length=1, max_length=100),
    kind: str = Query("test", pattern="^(test|pyq|dpp)$"),
    current_user: dict = Depends(get_current_active_user),
):
    """Questions of this attempt that the user has reported (latest report status per question)."""
    db = get_database()
    if kind == "pyq":
        a = await db.pyq_attempts.find_one({"id": attempt_id, "user_id": current_user["id"]}, {"_id": 0, "paper_id": 1})
        if not a:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found")
        question_ids = [q["id"] async for q in db.pyq_questions.find({"paper_id": a["paper_id"]}, {"id": 1, "_id": 0})]
    else:
        coll = db.dpp_attempts if kind == "dpp" else db.test_attempts
        attempt = await coll.find_one({"id": attempt_id, "user_id": current_user["id"]}, {"_id": 0, "questions.question_id": 1})
        if not attempt:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Attempt not found")
        question_ids = [q["question_id"] for q in attempt.get("questions", [])]
    cursor = db.question_reports.find(
        {"user_id": current_user["id"], "question_id": {"$in": question_ids}},
        {"_id": 0, "question_id": 1, "status": 1, "created_at": 1},
    ).sort("created_at", 1)

    latest = {}
    async for r in cursor:
        latest[r["question_id"]] = r["status"]  # later reports overwrite earlier ones

    return {
        "data": [{"question_id": qid, "status": s} for qid, s in latest.items()],
        "message": "Reported questions",
    }
