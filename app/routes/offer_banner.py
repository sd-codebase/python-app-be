"""Sign-in "what we offer" banner: public read for the apps and the website,
admin read / save / "show again to everyone".
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.database import get_database
from app.dependencies import require_admin
from app.models.offer_banner import AdminOfferBanner, OfferBannerState, SaveOfferBanner
from app.models.response import APIResponse
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/public", tags=["offer-banner"])
admin_router = APIRouter(prefix="/admin/offer-banner", tags=["admin-offer-banner"])

_ID = "banner"
_DEFAULT = {"enabled": True, "version": 1, "content": None}


async def _load(db) -> dict:
    doc = await db.offer_banner.find_one({"_id": _ID}, {"_id": 0})
    state = {**_DEFAULT, **(doc or {})}
    from app.routes.feature_flags import effective_flag  # setting `offer_banner_enabled` wins when it exists
    state["enabled"] = await effective_flag(db, "offer_banner_enabled", state["enabled"])
    return state


@router.get("/offer-banner", response_model=APIResponse[OfferBannerState])
@limiter.limit("120/minute")
async def get_offer_banner(request: Request):
    """No login needed: the banner is shown before sign-in."""
    state = await _load(get_database())
    return APIResponse(message="OK", data=OfferBannerState(**state))


@admin_router.get("", response_model=APIResponse[AdminOfferBanner])
async def admin_get(admin: dict = Depends(require_admin)):
    state = await _load(get_database())
    return APIResponse(message="OK", data=AdminOfferBanner(**state))


@admin_router.put("", response_model=APIResponse[AdminOfferBanner])
async def admin_save(data: SaveOfferBanner, admin: dict = Depends(require_admin)):
    """Save the text and the on/off switch. This never changes the version."""
    db = get_database()
    now = datetime.utcnow()
    await _ensure(db)
    await db.offer_banner.update_one(
        {"_id": _ID},
        {"$set": {
            "enabled": data.enabled,
            "content": data.content.model_dump(mode="json") if data.content else None,
            "updated_at": now,
        }},
    )
    return APIResponse(message="Saved", data=AdminOfferBanner(**await _load(db)))


@admin_router.post("/show-again", response_model=APIResponse[AdminOfferBanner])
async def admin_show_again(admin: dict = Depends(require_admin)):
    """Version +1, so everyone who ticked "Don't show this again" sees the banner once more."""
    db = get_database()
    await _ensure(db)
    await db.offer_banner.find_one_and_update(
        {"_id": _ID},
        {"$inc": {"version": 1}, "$set": {"bumped_at": datetime.utcnow()}},
        return_document=ReturnDocument.AFTER,
    )
    return APIResponse(message="Version raised", data=AdminOfferBanner(**await _load(db)))


async def _ensure(db) -> None:
    try:
        await db.offer_banner.update_one(
            {"_id": _ID}, {"$setOnInsert": {"enabled": True, "version": 1, "content": None}}, upsert=True
        )
    except DuplicateKeyError:
        pass  # another request created it first
