from typing import List
from fastapi import APIRouter, HTTPException, Depends, status

from app.database import get_database
from app.models.response import APIResponse
from app.models.set_test import SetTestType, SetTestResponse, SetTestListResponse
from app.dependencies import get_current_active_user

router = APIRouter(prefix="/set-tests", tags=["set-tests"])


def build_response(doc: dict) -> dict:
    """Build a response dict from a database document."""
    return {
        "id": doc["id"],
        "name": doc["name"],
        "time_limit_minutes": doc["time_limit_minutes"],
        "is_active": doc["is_active"],
        "test_type": doc["test_type"],
        "created_at": doc["created_at"],
        "updated_at": doc["updated_at"],
        "topic_id": doc.get("topic_id"),
        "chapter_id": doc.get("chapter_id"),
        "subject_id": doc.get("subject_id"),
        "course_id": doc.get("course_id"),
        "question_count": doc.get("question_count"),
        "marks_per_question": doc.get("marks_per_question"),
        "negative_marks": doc.get("negative_marks"),
        "difficulty": doc.get("difficulty"),
        "sections": doc.get("sections"),
        "subject_sections": doc.get("subject_sections"),
    }


@router.get("", response_model=APIResponse[List[SetTestListResponse]])
async def get_set_tests(
    test_type: SetTestType = None,
    is_active: bool = None,
    skip: int = 0,
    limit: int = 20,
    current_user: dict = Depends(get_current_active_user)
):
    """Get all set tests with optional filtering."""
    db = get_database()

    query = {}
    if test_type:
        query["test_type"] = test_type.value
    if is_active is not None:
        query["is_active"] = is_active

    cursor = db.set_tests.find(query).sort("created_at", -1).skip(skip).limit(limit)
    tests = await cursor.to_list(length=limit)

    return {
        "data": [
            {
                "id": t["id"],
                "name": t["name"],
                "time_limit_minutes": t["time_limit_minutes"],
                "is_active": t["is_active"],
                "test_type": t["test_type"],
                "course_id": t.get("course_id"),
                "created_at": t["created_at"],
                "updated_at": t["updated_at"],
            }
            for t in tests
        ],
        "message": "Set tests retrieved successfully"
    }


@router.get("/{set_test_id}", response_model=APIResponse[SetTestResponse])
async def get_set_test(
    set_test_id: str,
    current_user: dict = Depends(get_current_active_user)
):
    """Get a single set test by ID."""
    db = get_database()

    test = await db.set_tests.find_one({"id": set_test_id})

    if not test:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Set test not found"
        )

    return {
        "data": build_response(test),
        "message": "Set test retrieved successfully"
    }
