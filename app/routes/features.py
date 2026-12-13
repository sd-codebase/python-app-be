"""
Feature flags, kept in the database and read by the apps. Everything is off until switched on.

feature_flags: one document per flag, e.g. {key: "social_links", enabled: true}.
social_links (one document): {id: "links", items: {instagram, youtube, facebook, telegram,
whatsapp, x: url}} for the "Follow us on" section. Only https links are sent to the app.
"""


from typing import Any, Dict, List

from fastapi import APIRouter, Request

from app.database import get_database
from app.models.response import APIResponse
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/public", tags=["features"])

# A new feature gets its key here; it is off until a feature_flags document switches it on.
FLAGS = ("social_links",)
# Order in which the app lists them
PLATFORMS = ("instagram", "youtube", "facebook", "telegram", "whatsapp", "x")


def visible_links(flags: Dict[str, bool], links: Dict[str, str]) -> List[Dict[str, str]]:
    """What the app shows: nothing while the flag is off, else the platforms that have a link."""
    if not flags.get("social_links"):
        return []
    shown = ((p, str(links.get(p) or "").strip()) for p in PLATFORMS)
    return [{"platform": p, "url": url} for p, url in shown if url.startswith("https://")]


async def _state(db) -> Dict[str, Any]:
    flags = {key: False for key in FLAGS}
    async for doc in db.feature_flags.find({"key": {"$in": list(FLAGS)}}, {"_id": 0}):
        flags[doc["key"]] = bool(doc.get("enabled"))
    links = (await db.social_links.find_one({"id": "links"}) or {}).get("items", {})
    return {"flags": flags, "social_links": links}


@router.get("/app-features", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("120/minute")
async def app_features(request: Request):
    """No login needed: which features are on, with what they need to show."""
    state = await _state(get_database())
    return {"data": {"flags": state["flags"], "social_links": visible_links(state["flags"], state["social_links"])}, "message": "OK"}
