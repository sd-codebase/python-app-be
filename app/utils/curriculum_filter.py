"""Students must not see subjects and chapters switched off with is_active=false; the admin app still must.

Behind the `hide_inactive_curriculum` flag (admin App settings, default off). The caller counts as admin only
with a valid token whose user has role admin; everyone else (including old app versions, which send no token here) is a student.
"""
from fastapi import Request

from app.utils.security import decode_token


async def hide_inactive_for(db, request: Request) -> bool:
    from app.routes.feature_flags import flag_on  # local import: routes import this module

    version = request.headers.get("x-app-version")
    platform = (request.headers.get("x-app-platform") or "").lower() or None
    if not await flag_on(db, "hide_inactive_curriculum", None, version, platform):
        return False
    auth = request.headers.get("authorization") or ""
    if auth.lower().startswith("bearer "):
        payload = decode_token(auth[7:].strip())
        if payload and payload.get("sub"):
            user = await db.users.find_one({"id": payload["sub"]}, {"_id": 0, "role": 1})
            if user and user.get("role") == "admin":
                return False
    return True
