"""Screen settings for the apps: public read, admin read and save (one document per app)."""
from datetime import datetime

from fastapi import APIRouter, Depends, Request
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.database import get_database
from app.dependencies import require_admin
from app.models.response import APIResponse
from app.models.ui_config import AdminUiConfig, SaveUiConfig, UiConfigState
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/public", tags=["ui-config"])
admin_router = APIRouter(prefix="/admin/ui-config", tags=["admin-ui-config"])

_ID = "ui"


async def _load(db) -> dict:
    return await db.ui_configs.find_one({"key": _ID}, {"_id": 0, "key": 0}) or {}


@router.get("/ui-config", response_model=APIResponse[UiConfigState], response_model_exclude_none=True)
@limiter.limit("240/minute")
async def get_ui_config(request: Request):
    """No login needed: the app reads this while it starts."""
    return APIResponse(message="OK", data=UiConfigState(**await _load(get_database())))


@admin_router.get("", response_model=APIResponse[AdminUiConfig], response_model_exclude_none=True)
async def admin_get(admin: dict = Depends(require_admin)):
    return APIResponse(message="OK", data=AdminUiConfig(**await _load(get_database())))


@admin_router.put("", response_model=APIResponse[AdminUiConfig], response_model_exclude_none=True)
async def admin_save(data: SaveUiConfig, admin: dict = Depends(require_admin)):
    """Replace this app's settings. `home: null` goes back to the screen built into the app."""
    db = get_database()
    update = {"$set": {**data.model_dump(mode="json", exclude_none=True),
                       "home": data.home.model_dump(mode="json", exclude_none=True) if data.home else None,
                       "banners": data.banners.model_dump(mode="json", exclude_none=True) if data.banners else None,
                       "updated_at": datetime.utcnow()},
              "$inc": {"version": 1}}
    for attempt in (1, 2):
        try:
            saved = await db.ui_configs.find_one_and_update(
                {"key": _ID}, update, upsert=True, return_document=ReturnDocument.AFTER)
            break
        except DuplicateKeyError:
            if attempt == 2:
                raise  # two first saves at once: the second try updates the row just created
    return APIResponse(message="Saved", data=AdminUiConfig(**saved))
