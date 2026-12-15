"""Study material (theory / tables) for the school apps."""
from typing import Any, Dict, List

from fastapi import APIRouter, Query

from app.database import get_database
from app.models.response import APIResponse

router = APIRouter(prefix="/study-materials", tags=["study-materials"])


@router.get("", response_model=APIResponse[List[Dict[str, Any]]])
async def list_study_materials(chapter_id: str = Query(..., min_length=1)):
    """Active study material of one chapter, in book order."""
    db = get_database()
    cursor = db.study_materials.find(
        {"chapter_id": chapter_id, "is_active": {"$ne": False}},
        {"_id": 0, "id": 1, "chapter_id": 1, "topic_id": 1, "kind": 1, "title": 1, "content": 1, "order_num": 1},
    ).sort("order_num", 1)
    return {"data": await cursor.to_list(length=500), "message": "Study material retrieved successfully"}
