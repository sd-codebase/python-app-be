"""
What the app needs to share: a message picked at random and the link to put under it. Nothing is
built into the app, so both can change in the database at any time.

share_messages (written in advance, one document per test, plus one for sharing the app itself):
{test_type, ref_id, ref_name, lang, messages: [{text, active}]}. ref_id is the course (full_mock) /
subject / chapter / topic id, the paper slug (pyq), "<MMDD>:<subject_key>" (dpp) or "app" (app).

share_config (one document): {id: "links", android_url, ios_url, web_url, card_line}.
An app that is not on a store yet simply has no URL for it (web_url is used if set).
"""

import random
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse

router = APIRouter(prefix="/share", tags=["share"])

ATTEMPT_COLLECTIONS = {"test": "test_attempts", "pyq": "pyq_attempts", "dpp": "dpp_attempts"}


def message_key(kind: str, attempt: dict) -> Optional[Tuple[str, str]]:
    """(test_type, ref_id) of the share messages for an attempt, or None when it has no key."""
    if kind == "pyq":
        test_type, ref_id = "pyq", attempt.get("paper_slug")
    elif kind == "dpp":
        day, subject = attempt.get("key"), attempt.get("subject_key")
        test_type, ref_id = "dpp", f"{day}:{subject}" if day and subject else None
    else:
        test_type, ref_id = attempt.get("test_type"), attempt.get("reference_id")
        if test_type == "course":
            test_type = "full_mock"
    if not test_type or not ref_id:
        return None
    return test_type, ref_id


def pick_message(doc: Optional[dict]) -> Optional[str]:
    """One active text at random; None when there is nothing to pick from."""
    texts = [m["text"] for m in (doc or {}).get("messages", []) if m.get("active", True) and m.get("text")]
    return random.choice(texts) if texts else None


def pick_link(config: Optional[dict], platform: str) -> Optional[str]:
    """The stored link for this platform, else the web one; None when neither is set."""
    config = config or {}
    own = config.get(f"{platform}_url") if platform in ("android", "ios") else None
    return (own or config.get("web_url") or "").strip() or None


Platform = Query("android", pattern="^(android|ios|web)$")


@router.get("/app", response_model=APIResponse[Dict[str, Any]])
async def share_app(platform: str = Platform, current_user: dict = Depends(get_current_active_user)):
    """Sharing the app itself (Profile)."""
    db = get_database()
    message = pick_message(await db.share_messages.find_one({"test_type": "app", "ref_id": "app"}))
    link = pick_link(await db.share_config.find_one({"id": "links"}), platform)
    return {"data": {"message": message, "link": link}, "message": "Share details retrieved successfully"}


@router.get("/message", response_model=APIResponse[Dict[str, Any]])
async def share_message(
    attempt_id: str,
    kind: str = Query("test", pattern="^(test|pyq|dpp)$"),
    platform: str = Platform,
    current_user: dict = Depends(get_current_active_user),
):
    """Sharing the result of one of the user's own attempts. Any field can be null (the app copes)."""
    db = get_database()
    attempt = await db[ATTEMPT_COLLECTIONS[kind]].find_one(
        {"id": attempt_id, "user_id": current_user["id"]},
        {"_id": 0, "test_type": 1, "reference_id": 1, "paper_slug": 1, "key": 1, "subject_key": 1},
    )
    if attempt is None:
        raise HTTPException(status_code=404, detail="Attempt not found")

    message = None
    key = message_key(kind, attempt)
    if key:
        message = pick_message(await db.share_messages.find_one({"test_type": key[0], "ref_id": key[1]}))
    config = await db.share_config.find_one({"id": "links"}) or {}
    return {
        "data": {"message": message, "link": pick_link(config, platform), "card_line": config.get("card_line")},
        "message": "Share details retrieved successfully",
    }
