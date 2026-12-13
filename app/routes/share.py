"""
What the app needs to share: a message picked at random and the link to put under it. Nothing is
built into the app, so both can change in the database at any time.

share_messages (written in advance, one document per test, plus one for sharing the app itself):
{test_type, ref_id, ref_name, lang, messages: [{text, active}]}. ref_id is the course (full_mock) /
subject / chapter / topic id, the paper slug (pyq), "<MMDD>:<subject_key>" (dpp) or "app" (app).

The link under every shared message is the website's /get/<app> page. That page asks /share/links
for the store pages kept in share_config (one document): {id: "links", android_url, ios_url,
card_line, link_text}; a URL is left empty while an app is not on that store. link_text is the
words before the link in a shared message.
"""

import random
from typing import Any, Dict, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query

from app.config import settings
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


def share_link() -> str:
    """This app's /get page. The database name without hyphens is the app's name on the site."""
    app = "jeemain" if settings.database_name == "jee-mains" else settings.database_name.replace("-", "")
    return f"{settings.share_link_base}/{app}"


# Words before the link, unless share_config.link_text says otherwise (the Marathi apps get Marathi)
MARATHI_DATABASES = ("mpsc-gs", "police-bharti")


def link_text(config: Optional[dict]) -> str:
    default = "अ‍ॅप आत्ताच install करा:" if settings.database_name in MARATHI_DATABASES else "Install the app now:"
    return stored(config, "link_text") or default


def stored(config: Optional[dict], field: str) -> Optional[str]:
    """A link from share_config; None when it is not set."""
    return ((config or {}).get(field) or "").strip() or None


@router.get("/links", response_model=APIResponse[Dict[str, Any]])
async def store_links():
    """Public: the website's /get/<app> page asks which store pages exist."""
    config = await get_database().share_config.find_one({"id": "links"})
    return {
        "data": {"android_url": stored(config, "android_url"), "ios_url": stored(config, "ios_url")},
        "message": "Store links retrieved successfully",
    }


@router.get("/app", response_model=APIResponse[Dict[str, Any]])
async def share_app(current_user: dict = Depends(get_current_active_user)):
    """Sharing the app itself (Profile)."""
    db = get_database()
    message = pick_message(await db.share_messages.find_one({"test_type": "app", "ref_id": "app"}))
    config = await db.share_config.find_one({"id": "links"})
    return {"data": {"message": message, "link": share_link(), "link_text": link_text(config)}, "message": "Share details retrieved successfully"}


@router.get("/message", response_model=APIResponse[Dict[str, Any]])
async def share_message(
    attempt_id: str,
    kind: str = Query("test", pattern="^(test|pyq|dpp)$"),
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
        "data": {"message": message, "link": share_link(), "link_text": link_text(config), "card_line": config.get("card_line")},
        "message": "Share details retrieved successfully",
    }
