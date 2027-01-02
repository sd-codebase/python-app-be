"""Update dialog data and the forced-update gate.

Settings (feature_flags collection, edited in the admin dashboard, can have per-platform overrides):
  latest_version (string), min_supported_version (string), update_whats_new (json {title, items[]}),
  update_store_url (json {android, ios}), update_cutoff_date (string, shown in the dialog).
New apps send X-App-Version and X-App-Platform on every request. Below min_supported_version every request except
/api/public/* gets HTTP 426. Apps without the header (older builds) are never blocked here; they get the banner.
"""
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse

from app.database import get_database
from app.models.response import APIResponse
from app.routes.feature_flags import get_setting
from app.utils.app_version import update_status, version_lt
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/public", tags=["app-version"])

_CACHE: Dict[str, Any] = {}
_TTL = 30.0


async def minimum_for(db, version: Optional[str], platform: Optional[str]) -> Optional[str]:
    """min_supported_version for this platform, cached for 30 seconds per process (a DB error means no gate)."""
    key = f"min:{platform or ''}"
    hit = _CACHE.get(key)
    if hit and time.monotonic() - hit[0] < _TTL:
        return hit[1]
    try:
        value = await get_setting(db, "min_supported_version", None, None, version, platform)
    except Exception:
        return None
    _CACHE[key] = (time.monotonic(), value)
    return value


async def version_gate(request: Request, call_next):
    """HTTP middleware: 426 for builds below the minimum supported version."""
    path = request.url.path
    version = request.headers.get("x-app-version")
    if version and request.method != "OPTIONS" and not path.startswith("/api/public/"):
        platform = (request.headers.get("x-app-platform") or "").lower() or None
        # The web app is always the latest deploy; its version (sent since 2027-01) is never below a store minimum
        if platform == "web":
            return await call_next(request)
        minimum = await minimum_for(get_database(), version, platform)
        if minimum and version_lt(version, minimum):
            return JSONResponse(
                status_code=426,
                content={
                    "data": None,
                    "code": "update_required",
                    "message": "Please update the app to continue.",
                    "detail": "Please update the app to continue.",
                    "min_supported_version": minimum,
                },
            )
    return await call_next(request)


@router.get("/app-version", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("120/minute")
async def app_version(
    request: Request,
    version: str = Query(..., max_length=20),
    platform: Optional[str] = Query(None, max_length=10),
):
    """No login needed. What the update dialog and the forced screen show for this build."""
    db = get_database()
    latest = await get_setting(db, "latest_version", None, None, version, platform)
    minimum = await get_setting(db, "min_supported_version", None, None, version, platform)
    store_url = await get_setting(db, "update_store_url", {}, None, version, platform) or {}
    data = {
        "version": version,
        "latest_version": latest,
        "min_supported_version": minimum,
        **update_status(version, latest, minimum),
        "whats_new": await get_setting(db, "update_whats_new", None, None, version, platform),
        "cutoff_date": await get_setting(db, "update_cutoff_date", None, None, version, platform),
        "store_url": store_url.get(platform or "") if isinstance(store_url, dict) else None,
    }
    return APIResponse(message="OK", data=data)
