"""Sign-in "what we offer" banner: public read for the apps and the website,
admin read / save / "show again to everyone".
"""

from fastapi import APIRouter, Request

from app.database import get_database
from app.models.offer_banner import OfferBannerState
from app.models.response import APIResponse
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/public", tags=["offer-banner"])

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
