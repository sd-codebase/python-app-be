"""Per-app feature flags with version, platform and user targeting.

Apps ask `GET /features/me?version=&platform=` (login needed) and get only {key: true/false}.
The rules never leave the server. Admins edit flags under `/admin/feature-flags` (every change is
audited). Backend code checks a flag with `flag_on(...)`; a flag that does not exist is OFF.
The older public `/public/app-features` endpoint is untouched.
"""
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, field_validator

from app.database import get_database
from app.dependencies import get_current_active_user, require_admin
from app.models.response import APIResponse
from app.utils.feature_flags import (
    PLATFORMS, VALUE_TYPES, coerce_value, evaluate_all, evaluate_values, is_flag_on, is_value_setting, parse_version, resolve_value,
)

router = APIRouter(prefix="/features", tags=["feature-flags"])
admin_router = APIRouter(prefix="/admin/feature-flags", tags=["admin-feature-flags"])

KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,48}$")
_FIELDS = ("enabled", "platforms", "min_app_version", "max_app_version", "allow_users", "deny_users", "rollout_percent", "type", "value", "overrides")


class Override(BaseModel):
    value: Any
    users: List[str] = Field(default_factory=list)  # user ids or WhatsApp numbers
    platforms: List[str] = Field(default_factory=list)
    min_app_version: Optional[str] = None
    max_app_version: Optional[str] = None

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, value):
        return SaveFlag._platforms(value)

    @field_validator("min_app_version", "max_app_version")
    @classmethod
    def _version(cls, value):
        return SaveFlag._version(value)


class SaveFlag(BaseModel):
    type: str = "bool"  # bool = on/off flag; int, float, string, json = typed setting
    value: Any = None
    overrides: List[Override] = Field(default_factory=list)
    enabled: bool = False
    platforms: List[str] = Field(default_factory=list)
    min_app_version: Optional[str] = None
    max_app_version: Optional[str] = None
    allow_users: List[str] = Field(default_factory=list)  # user ids or WhatsApp numbers
    deny_users: List[str] = Field(default_factory=list)
    rollout_percent: Optional[int] = Field(None, ge=0, le=100)

    @field_validator("platforms")
    @classmethod
    def _platforms(cls, value):
        clean = [p.strip().lower() for p in value if p and p.strip()]
        bad = [p for p in clean if p not in PLATFORMS]
        if bad:
            raise ValueError(f"Unknown platform: {', '.join(bad)}")
        return sorted(set(clean))

    @field_validator("min_app_version", "max_app_version")
    @classmethod
    def _version(cls, value):
        value = (value or "").strip() or None
        if value and parse_version(value) is None:
            raise ValueError("Version must look like 1.3.2")
        return value

    @field_validator("type")
    @classmethod
    def _type(cls, value):
        if value != "bool" and value not in VALUE_TYPES:
            raise ValueError("Type must be bool, int, float, string or json")
        return value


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
    version: Optional[str] = Query(None, max_length=20),
    platform: Optional[str] = Query(None, max_length=10),
    current_user: dict = Depends(get_current_active_user),
):
    db = get_database()
    flags = [f async for f in db.feature_flags.find({}, {"_id": 0})]
    uid = current_user["id"]
    return APIResponse(message="OK", data={
        "flags": evaluate_all(flags, uid, version, platform),
        "settings": evaluate_values(flags, uid, version, platform),
    })


async def _resolve_users(db, values: List[str]) -> List[str]:
    """Turn WhatsApp numbers into user ids; ids pass through. Unknown numbers are an error."""
    out: List[str] = []
    for raw in values:
        value = raw.strip()
        if not value:
            continue
        if re.fullmatch(r"\+?\d{8,15}", value):
            digits = value.lstrip("+")
            user = await db.users.find_one({"whatsapp_number": {"$in": [value, digits, f"+{digits}"]}}, {"id": 1})
            if not user:
                raise HTTPException(status_code=404, detail=f"No user with number {value}")
            out.append(user["id"])
        else:
            out.append(value)
    return sorted(set(out))


@admin_router.get("", response_model=APIResponse[List[Dict[str, Any]]])
async def admin_list(admin: dict = Depends(require_admin)):
    db = get_database()
    rows = [f async for f in db.feature_flags.find({}, {"_id": 0}).sort("key", 1)]
    return APIResponse(message="OK", data=rows)


@admin_router.put("/{key}", response_model=APIResponse[Dict[str, Any]])
async def admin_save(key: str, data: SaveFlag, admin: dict = Depends(require_admin)):
    if not KEY_RE.match(key):
        raise HTTPException(status_code=400, detail="Key: lower-case letters, digits and _, starting with a letter")
    db = get_database()
    values = data.model_dump()
    values["allow_users"] = await _resolve_users(db, data.allow_users)
    values["deny_users"] = await _resolve_users(db, data.deny_users)
    if data.type == "bool":
        values["value"], values["overrides"] = None, []
    else:
        if data.value is None:
            raise HTTPException(status_code=400, detail="A value is required")
        try:
            values["value"] = coerce_value(data.type, data.value)
            for rule in values["overrides"]:
                rule["value"] = coerce_value(data.type, rule["value"])
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        for rule in values["overrides"]:
            rule["users"] = await _resolve_users(db, rule["users"])
    before = await db.feature_flags.find_one({"key": key}, {"_id": 0})
    now = datetime.utcnow()
    await db.feature_flags.update_one(
        {"key": key},
        {"$set": {**values, "updated_by": admin["id"], "updated_at": now}, "$setOnInsert": {"key": key}},
        upsert=True,
    )
    after = await db.feature_flags.find_one({"key": key}, {"_id": 0})
    await db.feature_flag_audit.insert_one({
        "key": key, "by": admin["id"], "at": now,
        "before": {k: (before or {}).get(k) for k in _FIELDS} if before else None,
        "after": {k: after.get(k) for k in _FIELDS},
    })
    return APIResponse(message="Saved", data=after)


@admin_router.get("/{key}/audit", response_model=APIResponse[List[Dict[str, Any]]])
async def admin_audit(key: str, admin: dict = Depends(require_admin)):
    db = get_database()
    rows = [r async for r in db.feature_flag_audit.find({"key": key}, {"_id": 0}).sort("at", -1).limit(100)]
    return APIResponse(message="OK", data=rows)
