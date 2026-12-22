"""Credits: wallet balance, ad rewards, review charges (apps) and the ledger / manual adjustments (admin).

Everything is behind the `credits` flag (settings). With the flag off for a user these endpoints report
{enabled: false} and the charge helpers do nothing, so behaviour is exactly as before.
Settings (all editable in the admin dashboard): credit_costs (json), credit_free_grant, credit_ad_reward,
credit_ad_daily_cap, credit_admin_max_adjust.
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.database import get_database
from app.dependencies import get_current_active_user, require_admin
from app.models.response import APIResponse
from app.routes.feature_flags import flag_on, get_setting
from app.utils import credits as cr
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/credits", tags=["credits"])
admin_router = APIRouter(prefix="/admin/credits", tags=["admin-credits"])

IST = timezone(timedelta(hours=5, minutes=30))


def _target(request: Optional[Request]):
    if request is None:
        return None, None
    return request.headers.get("x-app-version"), (request.headers.get("x-app-platform") or "").lower() or None


async def credits_on(db, user: dict, request: Optional[Request]) -> bool:
    version, platform = _target(request)
    return await flag_on(db, "credits", user, version, platform)


async def _settings(db, user, request) -> Dict[str, Any]:
    v, p = _target(request)
    return {
        "costs": cr.merge_costs(await get_setting(db, "credit_costs", None, user, v, p)),
        "free_grant": await get_setting(db, "credit_free_grant", cr.DEFAULT_FREE_GRANT, user, v, p),
        "ad_reward": await get_setting(db, "credit_ad_reward", cr.DEFAULT_AD_REWARD, user, v, p),
        "ad_cap": await get_setting(db, "credit_ad_daily_cap", cr.DEFAULT_AD_DAILY_CAP, user, v, p),
    }


def insufficient(e: cr.InsufficientCredits) -> HTTPException:
    return HTTPException(status_code=402, detail={"code": "insufficient_credits", "message": "Not enough credits", "needed": e.needed, "balance": e.balance})


async def charge_generation(db, user: dict, request: Optional[Request], test_type: str, ref_id: str) -> int:
    """Charge for generating a test or starting a paper. Returns the credits taken (0 when credits are off).
    Raises HTTP 402 when the balance is too low. The idempotency key is gen:<ref_id>, so a retry never charges twice."""
    if not await credits_on(db, user, request):
        return 0
    s = await _settings(db, user, request)
    kind = cr.COST_KEY.get(test_type, "chapter")
    cost = s["costs"][kind]["generate"]
    try:
        await cr.spend(db, user["id"], cost, "test_generate", {"kind": kind, "ref": ref_id}, f"gen:{ref_id}", free_grant=s["free_grant"])
    except cr.InsufficientCredits as e:
        raise insufficient(e)
    return cost


async def refund_generation(db, user_id: str, ref_id: str) -> None:
    """Give the generation charge back (generation failed). Safe to call when nothing was charged."""
    await cr.refund(db, user_id, f"gen:{ref_id}", "Test could not be generated")


@router.get("/me", response_model=APIResponse[Dict[str, Any]])
async def my_credits(request: Request, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    if not await credits_on(db, current_user, request):
        return APIResponse(message="OK", data={"enabled": False})
    s = await _settings(db, current_user, request)
    balance = await cr.ensure_wallet(db, current_user["id"], s["free_grant"])
    since = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    ads_today = await db.credit_ledger.count_documents({"user_id": current_user["id"], "type": "ad_reward", "at": {"$gte": since}})
    return APIResponse(message="OK", data={"enabled": True, "balance": balance, "costs": s["costs"],
                                           "ad_reward": s["ad_reward"], "ads_today": ads_today, "ads_cap": s["ad_cap"]})


class AdReward(BaseModel):
    nonce: str = Field(..., min_length=8, max_length=80)


@router.post("/ad-reward", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("12/minute")
async def ad_reward(request: Request, data: AdReward, current_user: dict = Depends(get_current_active_user)):
    """Credit for a watched rewarded ad. One credit grant per nonce; a daily cap (setting) applies.
    NOTE: the app reports the ad, the server cannot see it yet (AdMob server-side verification is a later step)."""
    db = get_database()
    if not await credits_on(db, current_user, request):
        raise HTTPException(status_code=404, detail="Not available")
    s = await _settings(db, current_user, request)
    since = datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc).replace(tzinfo=None)
    today = await db.credit_ledger.count_documents({"user_id": current_user["id"], "type": "ad_reward", "at": {"$gte": since}})
    key = f"ad:{current_user['id']}:{data.nonce}"
    already = await db.credit_ledger.find_one({"idem_key": key}, {"_id": 1})
    if not already and s["ad_cap"] > 0 and today >= s["ad_cap"]:
        raise HTTPException(status_code=429, detail={"code": "ad_cap_reached", "message": "Daily limit for watching ads reached"})
    if s["ad_reward"] <= 0:
        raise HTTPException(status_code=404, detail="Not available")
    balance = await cr.grant(db, current_user["id"], s["ad_reward"], "ad_reward", {}, key, "Watched an ad", free_grant=s["free_grant"])
    return APIResponse(message="OK", data={"balance": balance, "reward": s["ad_reward"]})


class ReviewCharge(BaseModel):
    kind: str = Field(..., pattern="^(test|pyq)$")
    attempt_id: str = Field(..., min_length=8, max_length=80)


@router.post("/charge-review", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("30/minute")
async def charge_review(request: Request, data: ReviewCharge, current_user: dict = Depends(get_current_active_user)):
    """Charge once for reviewing an attempt (a second call for the same attempt is free)."""
    db = get_database()
    if not await credits_on(db, current_user, request):
        return APIResponse(message="OK", data={"enabled": False, "charged": 0})
    if data.kind == "pyq":
        attempt = await db.pyq_attempts.find_one({"id": data.attempt_id, "user_id": current_user["id"]}, {"_id": 0, "id": 1})
        test_type = "pyq"
    else:
        attempt = await db.test_attempts.find_one({"id": data.attempt_id, "user_id": current_user["id"]}, {"_id": 0, "id": 1, "test_type": 1, "test_id": 1})
        test_type = (attempt or {}).get("test_type")
        if attempt and not test_type and attempt.get("test_id"):
            t = await db.generated_tests.find_one({"id": attempt["test_id"]}, {"_id": 0, "test_type": 1})
            test_type = (t or {}).get("test_type")
    if not attempt:
        raise HTTPException(status_code=404, detail="Attempt not found")
    s = await _settings(db, current_user, request)
    kind = cr.COST_KEY.get(test_type or "", "chapter")
    cost = s["costs"][kind]["review"]
    key = f"review:{data.attempt_id}"
    first = not await db.credit_ledger.find_one({"idem_key": key}, {"_id": 1})
    try:
        balance = await cr.spend(db, current_user["id"], cost, "test_review", {"kind": kind, "attempt": data.attempt_id}, key, free_grant=s["free_grant"])
    except cr.InsufficientCredits as e:
        raise insufficient(e)
    return APIResponse(message="OK", data={"enabled": True, "charged": cost if first else 0, "balance": balance})


# ---------------- admin ----------------

@admin_router.get("/{user_id}", response_model=APIResponse[Dict[str, Any]])
async def admin_wallet(user_id: str, admin: dict = Depends(require_admin)):
    db = get_database()
    balance = await cr.get_balance(db, user_id)
    rows = [r async for r in db.credit_ledger.find({"user_id": user_id}, {"_id": 0}).sort("at", -1).limit(300)]
    return APIResponse(message="OK", data={"balance": balance, "ledger": rows})


class Adjust(BaseModel):
    amount: int = Field(..., description="Positive adds credits, negative takes them away")
    reason: str = Field(..., min_length=3, max_length=200)


@admin_router.post("/{user_id}/adjust", response_model=APIResponse[Dict[str, Any]])
async def admin_adjust(user_id: str, data: Adjust, admin: dict = Depends(require_admin)):
    db = get_database()
    if data.amount == 0:
        raise HTTPException(status_code=400, detail="Amount cannot be 0")
    if not await db.users.find_one({"id": user_id}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="User not found")
    cap = await get_setting(db, "credit_admin_max_adjust", 5000)
    if abs(data.amount) > cap:
        raise HTTPException(status_code=400, detail=f"Largest allowed adjustment is {cap}")
    free = await get_setting(db, "credit_free_grant", cr.DEFAULT_FREE_GRANT)
    try:
        if data.amount > 0:
            balance = await cr.grant(db, user_id, data.amount, "admin_credit", {}, None, data.reason, admin["id"], free_grant=free)
        else:
            balance = await cr.spend(db, user_id, -data.amount, "admin_debit", {}, None, data.reason, admin["id"], free_grant=free)
    except cr.InsufficientCredits as e:
        raise HTTPException(status_code=400, detail=f"The balance is only {e.balance}")
    return APIResponse(message="Saved", data={"balance": balance})
