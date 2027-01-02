import csv
import io
import json
import re
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo
from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pymongo.errors import BulkWriteError

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.activity_log import ActivityBatchRequest, ActivityBatchResponse, ActivityLinkRequest, ActivityLinkResponse
from app.models.response import APIResponse
from app.utils.security import decode_token

router = APIRouter(prefix="/activity-logs", tags=["activity-logs"])

# Logs must be accepted before login, so auth is optional here
optional_security = HTTPBearer(auto_error=False)

MAX_PROPS_BYTES = 8 * 1024

# Export/delete only reach logs at least this many days old; dates are IST calendar days
RETENTION_MIN_DAYS = 10
APP_TIMEZONE = ZoneInfo("Asia/Kolkata")

EXPORT_COLUMNS = [
    "client_ts", "received_at", "name", "category", "screen", "duration_ms",
    "user_id", "user_name", "whatsapp_number", "user_type", "pre_login", "linked_at",
    "device_id", "session_id", "seq", "app_variant", "app_version", "app_build", "platform", "ip",
    "props",
]


async def get_optional_user(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(optional_security),
) -> Optional[dict]:
    """Resolve the user from a bearer token if one is present and valid, else None."""
    if credentials is None:
        return None

    payload = decode_token(credentials.credentials)
    if not payload or not payload.get("sub"):
        return None

    db = get_database()
    if await db.blacklisted_tokens.find_one({"token": credentials.credentials}):
        return None

    return await db.users.find_one({"id": payload["sub"]})


def get_client_ip(request: Request) -> Optional[str]:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    real_ip = request.headers.get("x-real-ip")
    if real_ip:
        return real_ip
    return request.client.host if request.client else None


def limit_props(props: dict) -> dict:
    """Keep stored props small; oversized payloads are replaced by a truncated marker."""
    encoded = json.dumps(props, default=str)
    if len(encoded.encode("utf-8")) <= MAX_PROPS_BYTES:
        return props
    return {"_truncated": True, "_preview": encoded[:1000]}


@router.post("/batch", response_model=APIResponse[ActivityBatchResponse])
async def ingest_activity_batch(
    data: ActivityBatchRequest,
    request: Request,
    current_user: Optional[dict] = Depends(get_optional_user),
):
    """Store a batch of activity events from the app. Works before and after login."""
    db = get_database()
    now = datetime.utcnow()
    ip = get_client_ip(request)
    device = data.device.model_dump()
    # The app also sends platform / version / build as headers on every request (web since 2027-01); fill what the body lacks
    for field, header in (("platform", "x-app-platform"), ("app_version", "x-app-version"), ("build_version", "x-app-build")):
        if not device.get(field) and request.headers.get(header):
            device[field] = request.headers.get(header)[:50]

    token_user_id = current_user["id"] if current_user else None
    token_user_type = current_user.get("user_type", "regular") if current_user else None

    docs = []
    for event in data.events:
        # Only trust the device's user_id when the request is authenticated as that user
        if event.user_id and event.user_id == token_user_id:
            user_id = token_user_id
            user_type = token_user_type
            claimed_user_id = None
        else:
            user_id = None
            user_type = None
            claimed_user_id = event.user_id

        docs.append({
            "event_id": event.event_id,
            "name": event.name,
            "category": event.category.value,
            "client_ts": event.ts,
            "received_at": now,
            "device_id": data.device_id,
            "session_id": event.session_id,
            "seq": event.seq,
            "screen": event.screen,
            "duration_ms": event.duration_ms,
            "user_id": user_id,
            "user_type": user_type,
            "claimed_user_id": claimed_user_id,
            "pre_login": event.pre_login,
            "linked_at": None,
            "props": limit_props(event.props),
            "app_variant": device.get("app_variant"),
            "app_version": device.get("app_version"),
            "platform": device.get("platform"),
            "app_build": device.get("build_version"),
            "ip": ip,
        })

    accepted = len(docs)
    duplicates = 0
    if docs:
        try:
            await db.activity_logs.insert_many(docs, ordered=False)
        except BulkWriteError as e:
            # Retried batches resend already-stored events; skip those (duplicate event_id)
            write_errors = e.details.get("writeErrors", [])
            duplicates = sum(1 for err in write_errors if err.get("code") == 11000)
            if duplicates != len(write_errors):
                raise
            accepted -= duplicates

    device_update = {
        "$set": {"info": device, "last_seen": now, "last_ip": ip},
        "$setOnInsert": {"first_seen": now},
    }
    if token_user_id:
        device_update["$set"]["last_user_id"] = token_user_id
        device_update["$addToSet"] = {"user_ids": token_user_id}
    await db.activity_devices.update_one({"device_id": data.device_id}, device_update, upsert=True)

    return {
        "data": {"accepted": accepted, "duplicates": duplicates},
        "message": "Activity logged",
    }


@router.post("/link", response_model=APIResponse[ActivityLinkResponse])
async def link_device_activity(
    data: ActivityLinkRequest,
    current_user: dict = Depends(get_current_active_user),
):
    """Attach this device's pre-login activity to the user who just logged in.

    Also claims events from old guest sessions on this device (user_type "temp"),
    which may still exist in the activity log from before guest access was removed.
    """
    db = get_database()
    now = datetime.utcnow()

    result = await db.activity_logs.update_many(
        {
            "device_id": data.device_id,
            "client_ts": {"$lte": now},
            "claimed_user_id": None,
            "$or": [{"user_id": None}, {"user_type": "temp"}],
        },
        {
            "$set": {
                "user_id": current_user["id"],
                "user_type": current_user.get("user_type", "regular"),
                "pre_login": True,
                "linked_at": now,
            }
        },
    )

    await db.activity_devices.update_one(
        {"device_id": data.device_id},
        {
            "$set": {"last_user_id": current_user["id"], "last_seen": now},
            "$addToSet": {"user_ids": current_user["id"]},
            "$setOnInsert": {"first_seen": now, "info": {}},
        },
        upsert=True,
    )

    return {
        "data": {"linked": result.modified_count},
        "message": "Activity linked to user",
    }
