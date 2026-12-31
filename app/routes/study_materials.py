"""Study material (theory / tables) for the school apps."""
from typing import Any, Dict, List

from fastapi import APIRouter, Query

from app.database import get_database
from app.models.response import APIResponse
from app.utils.study_pages import study_page_url

router = APIRouter(prefix="/study-materials", tags=["study-materials"])


@router.get("", response_model=APIResponse[List[Dict[str, Any]]])
async def list_study_materials(chapter_id: str = Query(..., min_length=1)):
    """Active study material of one chapter, in book order."""
    db = get_database()
    items = await _materials_of(db, chapter_id)
    if not items:
        items = await _same_subject_fallback(db, chapter_id)
    return {"data": items, "message": "Study material retrieved successfully"}


@router.get("/page", response_model=APIResponse[Dict[str, Any]])
async def study_page_of_chapter(chapter_id: str = Query(..., min_length=1)):
    """Self-study page of one chapter: {"chapter_id", "url"}; url is null when the chapter has none."""
    url = await study_page_url(get_database(), chapter_id)
    return {"data": {"chapter_id": chapter_id, "url": url}, "message": "Study page retrieved successfully"}


async def _materials_of(db, chapter_id: str) -> List[Dict[str, Any]]:
    cursor = db.study_materials.find(
        {"chapter_id": chapter_id, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "chapter_id": 1, "topic_id": 1, "kind": 1, "title": 1, "content": 1, "order_num": 1},
    ).sort("order_num", 1)
    return await cursor.to_list(length=500)


async def _same_subject_fallback(db, chapter_id: str) -> List[Dict[str, Any]]:
    """Temporary (until the Study row is gone from every released build): a chapter with no study
    material shows that of the first chapter, in book order, of the same subject that has some."""
    chapter = await db.chapters.find_one({"id": chapter_id}, {"_id": 0, "subject_id": 1})
    if not chapter or not chapter.get("subject_id"):
        return []
    ids = [
        c["id"]
        async for c in db.chapters.find(
            {"subject_id": chapter["subject_id"], "is_active": {"$ne": False}}, {"_id": 0, "id": 1}
        ).sort("order_num", 1)
    ]
    with_material = set(
        await db.study_materials.distinct("chapter_id", {"chapter_id": {"$in": ids}, "is_active": {"$ne": False}})
    )
    donor = next((i for i in ids if i in with_material), None)
    return await _materials_of(db, donor) if donor else []
