"""Self-study pages (school apps): one interactive HTML page per chapter, served publicly by
selfstudy.entrancemocktest.in/<page_id>. Rows live in the `study_pages` collection."""
from typing import Dict, Iterable, Optional

from app.config import settings


def page_url(page_id: str) -> str:
    return f"{settings.selfstudy_base_url.rstrip('/')}/{page_id}"


async def study_page_urls(db, chapter_ids: Iterable[str]) -> Dict[str, str]:
    """chapter_id -> page URL for the active, checked page of each chapter (newest version wins)."""
    ids = [i for i in chapter_ids if i]
    if not ids:
        return {}
    out: Dict[str, str] = {}
    cursor = db.study_pages.find(
        {"chapter_id": {"$in": ids}, "is_active": True, "checked": True},
        {"_id": 0, "id": 1, "chapter_id": 1, "version": 1},
    ).sort("version", 1)
    async for row in cursor:
        out[row["chapter_id"]] = page_url(row["id"])
    return out


async def study_page_url(db, chapter_id: str) -> Optional[str]:
    return (await study_page_urls(db, [chapter_id])).get(chapter_id)
