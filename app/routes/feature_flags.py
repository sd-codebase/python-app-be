"""Per-app feature flags with version, platform and user targeting.

Apps ask `GET /features/me?version=&platform=` (login needed) and get only {key: true/false}.
The rules never leave the server. Backend code checks a flag with `flag_on(...)`; a flag that does not exist is OFF.
The older public `/public/app-features` endpoint is untouched.
"""
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, Query, Request

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.utils.feature_flags import (
    evaluate_all, evaluate_values, is_flag_on, is_value_setting, resolve_value,
)

router = APIRouter(prefix="/features", tags=["feature-flags"])

async def get_setting(db, key: str, default: Any = None, user: Optional[dict] = None, version: Optional[str] = None, platform: Optional[str] = None) -> Any:
    """Use inside any endpoint that reads a typed setting. A missing or non-typed setting returns `default`."""
    doc = await db.feature_flags.find_one({"key": key}, {"_id": 0})
    if not doc or not is_value_setting(doc):
        return default
    value = resolve_value(doc, (user or {}).get("id"), version, platform)
    return default if value is None else value


async def effective_flag(db, key: str, fallback: bool, user: Optional[dict] = None, version: Optional[str] = None, platform: Optional[str] = None) -> bool:
    """Read-through for an older on/off setting: the new flag document wins when it exists, else `fallback` (the old value)."""
    flag = await db.feature_flags.find_one({"key": key}, {"_id": 0})
    if not flag or is_value_setting(flag):
        return fallback
    return is_flag_on(flag, (user or {}).get("id"), version, platform)


async def flag_on(db, key: str, user: Optional[dict], version: Optional[str] = None, platform: Optional[str] = None) -> bool:
    """Use inside any endpoint that is behind a flag. A missing flag is off."""
    flag = await db.feature_flags.find_one({"key": key}, {"_id": 0})
    if not flag:
        return False
    return is_flag_on(flag, (user or {}).get("id"), version, platform)


@router.get("/me", response_model=APIResponse[Dict[str, Any]])
async def my_flags(
    request: Request,
    version: Optional[str] = Query(None, max_length=20),
    platform: Optional[str] = Query(None, max_length=10),
    current_user: dict = Depends(get_current_active_user),
):
    db = get_database()
    flags = [f async for f in db.feature_flags.find({}, {"_id": 0})]
    uid = current_user["id"]
    data = {
        "flags": evaluate_all(flags, uid, version, platform),
        "settings": evaluate_values(flags, uid, version, platform),
    }
    from app.utils.subscriptions import pro_fields
    data.update(await pro_fields(db, current_user, request))  # pro, pro_until only while `subscriptions` is on
    return APIResponse(message="OK", data=data)
