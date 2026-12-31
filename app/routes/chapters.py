from typing import List, Optional
from fastapi import APIRouter, HTTPException, Query

from app.database import get_database
from app.models.chapter import Chapter
from app.models.response import APIResponse
from app.utils.school import is_school
from app.utils.study_pages import study_page_url, study_page_urls

router = APIRouter(prefix="/chapters", tags=["chapters"])


def chapter_list_query(subject_id: Optional[str], is_active: Optional[bool], school: bool, for_study: bool) -> dict:
    query = {}
    if subject_id:
        query["subject_id"] = subject_id
    if is_active is not None:
        query["is_active"] = is_active
    else:
        query["is_active"] = {"$ne": False}  # hidden chapters are not shown to students
    if school and not for_study:
        # Chapters with no chapter test (study material only, or too few questions) are left out of the list.
        # Self study (for_study=true) keeps them: they can still have a self-study page.
        query["study_material_only"] = {"$ne": True}
        query["skip_chapter_test"] = {"$ne": True}
    return query


@router.get("/", response_model=APIResponse[List[Chapter]])
async def get_chapters(
    skip: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=1000),
    subject_id: Optional[str] = None,
    is_active: Optional[bool] = None,
    for_study: bool = False,
):
    db = get_database()
    query = chapter_list_query(subject_id, is_active, is_school(), for_study)

    cursor = db.chapters.find(query).sort("order_num", 1).skip(skip).limit(limit)
    chapters = await cursor.to_list(length=limit)
    if is_school():
        urls = await study_page_urls(db, [c.get("id") for c in chapters])
        for c in chapters:
            c["study_page_url"] = urls.get(c.get("id"))
    return {"data": chapters, "message": "Chapters retrieved successfully"}


@router.get("/{chapter_id}", response_model=APIResponse[Chapter])
async def get_chapter(chapter_id: str):
    db = get_database()
    chapter = await db.chapters.find_one({"id": chapter_id})
    if not chapter:
        raise HTTPException(status_code=404, detail="Chapter not found")
    if is_school():
        chapter["study_page_url"] = await study_page_url(db, chapter_id)
    return {"data": chapter, "message": "Chapter retrieved successfully"}
