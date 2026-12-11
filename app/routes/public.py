import re

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from app.database import get_database
from app.models.question import PublicQuestion, PublicSolution
from app.models.response import APIResponse
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/public/questions", tags=["public"])
solutions_router = APIRouter(prefix="/public/solutions", tags=["public"])
render_router = APIRouter(prefix="/public/render", tags=["public"])

_VALID_ID = re.compile(r'^[a-zA-Z0-9_-]+$')


def answer_note_from(question: dict):
    """Dispute / no-key info from extra.solution_meta (written by the solution-generation job). None when there is nothing to show."""
    meta = (question.get("extra") or {}).get("solution_meta") or {}
    dispute = meta.get("dispute")
    if dispute and not dispute.get("resolved"):
        return {"kind": "dispute", "answer_key": question.get("answer") or dispute.get("key"), "model_answer": dispute.get("model_answer")}
    if meta.get("no_key") and meta.get("model_answer"):
        return {"kind": "no_key", "answer_key": None, "model_answer": meta.get("model_answer")}
    return None


@router.get("/{question_id}", response_model=APIResponse[PublicQuestion])
@limiter.limit("500/minute")
async def get_question_public(request: Request, question_id: str):
    """
    Fetch a question by ID without authentication (public endpoint).

    This endpoint is rate-limited to 500 requests per minute per IP to prevent abuse.
    Returns limited fields: id, question, options, has_integer_answer, resources_directory, level, pyo.
    """
    db = get_database()
    question = await db.questions.find_one({"id": question_id})
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")

    # Get resources_directory from topics collection
    resources_directory = None
    if question.get("topic_id"):
        topic = await db.topics.find_one({"id": question["topic_id"]})
        if topic:
            resources_directory = topic.get("resources_directory")

    # Passage for comprehension questions (JEE Advanced only; NEET / JEE Main have no paragraph_id)
    paragraph = None
    if question.get("paragraph_id"):
        paragraph_doc = await db.paragraphs.find_one({"id": question["paragraph_id"]})
        if paragraph_doc and paragraph_doc.get("content"):
            paragraph = {"id": paragraph_doc["id"], "content": paragraph_doc["content"]}

    # Build public response with only required fields
    public_question = {
        "id": question["id"],
        "question": question["question"],
        "options": question.get("options") or {},  # Ensure it's always a dict, never None
        "has_integer_answer": question.get("has_integer_answer") or False,
        "resources_directory": resources_directory,
        "level": question.get("level") or 0,
        "pyo": question.get("pyo"),
        "type": question.get("type"),
        "paragraph": paragraph,
    }

    return {"data": public_question, "message": "Question retrieved successfully"}


@solutions_router.get("/{solution_id}", response_model=APIResponse[PublicSolution])
@limiter.limit("500/minute")
async def get_solution_public(request: Request, solution_id: str):
    if not _VALID_ID.match(solution_id):
        return JSONResponse(status_code=400, content={"error": "Invalid solution ID"})

    db = get_database()
    question = await db.questions.find_one({"id": solution_id})
    if not question:
        return JSONResponse(status_code=404, content={"error": "Solution not found"})

    solutions = question.get("solutions") or []
    solution_text = solutions[0] if solutions else None
    if not solution_text:
        return JSONResponse(status_code=404, content={"error": "Solution not found"})

    return {"data": {"solution": solution_text, "answer_note": answer_note_from(question)}, "message": "Success"}


# ---------- one call for the question renderer ----------

RENDER_KINDS = ("test", "dpp", "pyq")


async def _bank_question_for_render(db, question_id: str, with_solution: bool) -> dict:
    """A question-bank question (normal tests and daily practice both use the bank)."""
    question = await db.questions.find_one({"id": question_id})
    if not question:
        raise HTTPException(status_code=404, detail="Question not found")

    resources_directory = None
    if question.get("topic_id"):
        topic = await db.topics.find_one({"id": question["topic_id"]})
        if topic:
            resources_directory = topic.get("resources_directory")

    paragraph = None
    if question.get("paragraph_id"):
        doc = await db.paragraphs.find_one({"id": question["paragraph_id"]})
        if doc and doc.get("content"):
            paragraph = {"id": doc["id"], "content": doc["content"]}

    data = {
        "id": question["id"],
        "question": question["question"],
        "options": question.get("options") or {},
        "has_integer_answer": question.get("has_integer_answer") or False,
        "resources_directory": resources_directory,
        "level": question.get("level") or 0,
        "pyo": question.get("pyo"),
        "type": question.get("type"),
        "paragraph": paragraph,
        "is_scored": True,
    }
    if with_solution:
        solutions = question.get("solutions") or []
        data["solution"] = solutions[0] if solutions else None
        data["answer_note"] = answer_note_from(question)
    return data


async def _pyq_question_for_render(db, question_id: str, with_solution: bool) -> dict:
    """A previous-year paper question. Images come from the question's own resources_directory."""
    q = await db.pyq_questions.find_one({"id": question_id}, {"_id": 0})
    if not q:
        raise HTTPException(status_code=404, detail="Question not found")
    paper = await db.pyq_papers.find_one({"id": q["paper_id"], "status": "published"}, {"_id": 1})
    if not paper:
        raise HTTPException(status_code=404, detail="Question not found")

    paragraph = None
    if q.get("paragraph_id"):
        doc = await db.pyq_paragraphs.find_one({"id": q["paragraph_id"]}, {"_id": 0})
        if doc and doc.get("content"):
            paragraph = {"id": doc["id"], "content": doc["content"]}

    data = {
        "id": q["id"],
        "question": q.get("question") or "",
        "options": q.get("options") or {},
        "has_integer_answer": bool(q.get("has_integer_answer")),
        "resources_directory": q.get("resources_directory"),
        "level": 0,
        "pyo": None,
        "type": q.get("type"),
        "paragraph": paragraph,
        "is_scored": bool(q.get("is_scored", True)),
    }
    if with_solution:
        solutions = q.get("solutions") or []
        data["solution"] = solutions[0] if solutions else None
        data["answer_note"] = answer_note_from(q)
    return data


@render_router.get("/{kind}/{question_id}", response_model=APIResponse[dict])
@limiter.limit("500/minute")
async def render_question(request: Request, kind: str, question_id: str, solution: str = "no"):
    """
    The single call the question renderer makes. `kind` says where the question lives:
    test (normal tests), dpp (daily practice) or pyq (previous-year papers); the backend picks
    the collection. solution=yes (review screens) adds the solution and any answer note;
    solution=no (quiz screens) returns the question and options only. Never returns the answer key.
    """
    if kind not in RENDER_KINDS:
        return JSONResponse(status_code=400, content={"error": "Invalid kind"})
    if not _VALID_ID.match(question_id):
        return JSONResponse(status_code=400, content={"error": "Invalid question ID"})

    db = get_database()
    with_solution = solution.lower() == "yes"
    if kind == "pyq":
        data = await _pyq_question_for_render(db, question_id, with_solution)
    else:
        data = await _bank_question_for_render(db, question_id, with_solution)
    return {"data": data, "message": "Question retrieved successfully"}
