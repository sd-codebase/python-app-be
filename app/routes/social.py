"""Private endpoints for the social-media post page on the website.

Every call needs the X-Social-Key header. With SOCIAL_POST_KEY unset the endpoints do not exist (404).
Unlike the public renderer endpoint these return the answer key, so the key must stay on the website server.
"""
import hmac
import random
from typing import Optional

from fastapi import APIRouter, Header, HTTPException, Query

from app.config import settings
from app.database import get_database
from app.routes.public import _bank_question_for_render, _pyq_question_for_render

router = APIRouter(prefix="/social", tags=["social"])

KINDS = ("test", "pyq")
# A post has to be readable on a phone screen, so very long questions are not picked for a batch.
MAX_QUESTION_CHARS = 260
MAX_OPTION_CHARS = 90


def _check_key(key: Optional[str]) -> None:
    expected = settings.social_post_key
    if not expected or not key or not hmac.compare_digest(key.encode(), expected.encode()):
        raise HTTPException(status_code=404, detail="Not found")


async def _name(collection, doc_id: Optional[str]) -> Optional[str]:
    if not doc_id:
        return None
    doc = await collection.find_one({"id": doc_id}, {"name": 1})
    return doc.get("name") if doc else None


def is_postable(q: dict) -> bool:
    """Short, single-answer, four-option questions with a solution, no figures and no answer dispute."""
    options = q.get("options") or {}
    meta = (q.get("extra") or {}).get("solution_meta") or {}
    texts = [q.get("question") or "", *[str(v) for v in options.values()]]
    return (
        len(options) == 4
        and str(q.get("answer") or "").strip() in options
        and bool(q.get("solutions") and q["solutions"][0])
        and not q.get("has_integer_answer")
        and not q.get("paragraph_id")
        and not meta.get("dispute")
        and not meta.get("no_key")
        and len(texts[0]) <= MAX_QUESTION_CHARS
        and all(len(t) <= MAX_OPTION_CHARS for t in texts[1:])
        # figures and tables do not fit the post layout
        and not any(m in t for t in texts for m in ("{{", "<img", "![", ".png", ".jpg", "\\begin{array}", "\\begin{tabular}", "|--"))
    )


@router.get("/question/{kind}/{question_id}")
async def social_question(kind: str, question_id: str, x_social_key: Optional[str] = Header(default=None)):
    _check_key(x_social_key)
    if kind not in KINDS:
        raise HTTPException(status_code=400, detail="Invalid kind")
    db = get_database()
    if kind == "pyq":
        data = await _pyq_question_for_render(db, question_id, True)
        q = await db.pyq_questions.find_one({"id": question_id}, {"_id": 0})
        paper = await db.pyq_papers.find_one({"id": q["paper_id"]}, {"_id": 0, "title": 1, "name": 1})
        subject = q.get("subject_name")
        chapter = (paper or {}).get("title") or (paper or {}).get("name")
    else:
        data = await _bank_question_for_render(db, question_id, True)
        q = await db.questions.find_one({"id": question_id})
        chapter_id = q.get("chapter_id")
        if not chapter_id and q.get("topic_id"):
            topic = await db.topics.find_one({"id": q["topic_id"]}, {"chapter_id": 1})
            chapter_id = (topic or {}).get("chapter_id")
        chapter_doc = await db.chapters.find_one({"id": chapter_id}) if chapter_id else None
        chapter = (chapter_doc or {}).get("name")
        subject = await _name(db.subjects, q.get("subject_id") or (chapter_doc or {}).get("subject_id"))
    data.update({"answer": str(q.get("answer") or ""), "subject": subject, "chapter": chapter})
    return {"data": data, "message": "Question retrieved successfully"}


def spread(groups: dict, count: int) -> list:
    """Take ids in turn from every subject, and inside a subject from every chapter."""
    subjects: dict = {}
    for (subject, _), ids in groups.items():
        random.shuffle(ids)
        subjects.setdefault(subject, []).append(ids)
    for chapters in subjects.values():
        random.shuffle(chapters)
    picked: list = []
    while subjects and len(picked) < count:
        for subject in list(subjects):
            chapters = subjects[subject]
            ids = chapters.pop(0)
            picked.append(ids.pop())
            if ids:
                chapters.append(ids)
            if not chapters:
                del subjects[subject]
    return picked[:count]


@router.get("/queue")
async def social_queue(count: int = Query(500, ge=1, le=3000), x_social_key: Optional[str] = Header(default=None)):
    """Random postable question ids, in posting order: subjects and chapters take turns."""
    _check_key(x_social_key)
    db = get_database()
    chapters = {c["id"]: c.get("subject_id") async for c in db.chapters.find({}, {"id": 1, "subject_id": 1})}
    topics = {t["id"]: t.get("chapter_id") async for t in db.topics.find({}, {"id": 1, "chapter_id": 1})}
    pipeline = [
        {"$match": {"is_active": {"$ne": False}, "solutions.0": {"$exists": True, "$nin": [None, ""]}}},
        # only what is_postable reads: the solution texts are large and there are many questions
        {"$project": {"_id": 0, "id": 1, "question": 1, "options": 1, "answer": 1, "has_integer_answer": 1,
                      "paragraph_id": 1, "extra.solution_meta": 1, "subject_id": 1, "chapter_id": 1, "topic_id": 1}},
    ]
    groups: dict = {}
    async for q in db.questions.aggregate(pipeline):
        q["solutions"] = [True]  # already checked by the match
        if not is_postable(q):
            continue
        chapter = q.get("chapter_id") or topics.get(q.get("topic_id"))
        groups.setdefault((q.get("subject_id") or chapters.get(chapter), chapter), []).append(q["id"])
    return {"data": {"ids": spread(groups, count)}, "message": "Success"}
