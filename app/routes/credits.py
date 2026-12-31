"""Credits: wallet balance, ad rewards, review charges (apps).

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
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.routes.feature_flags import flag_on, get_setting
from app.utils import credits as cr
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/credits", tags=["credits"])

IST = timezone(timedelta(hours=5, minutes=30))


def _target(request: Optional[Request]):
    if request is None:
        return None, None
    return request.headers.get("x-app-version"), (request.headers.get("x-app-platform") or "").lower() or None


async def credits_on(db, user: dict, request: Optional[Request]) -> bool:
    """Credits count only while `credits` is on AND `subscriptions` is off: with subscriptions nothing is charged anywhere."""
    version, platform = _target(request)
    if not await flag_on(db, "credits", user, version, platform):
        return False
    from app.utils.subscriptions import subs_on
    return not await subs_on(db, user, request)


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


async def review_locked(db, user: dict, request: Optional[Request], test_type: Optional[str], attempt_id: str) -> bool:
    """True when this attempt's review must be paid for and has not been yet. Needs BOTH the `credits` flag and the
    `review_gate` flag for the user and app version (so old app builds, which cannot pay, are never locked out).
    Free reviews (cost 0) and attempts already paid (ledger key review:<attempt_id>) are never locked."""
    if not await credits_on(db, user, request):
        return False
    v, p = _target(request)
    if not await flag_on(db, "review_gate", user, v, p):
        return False
    s = await _settings(db, user, request)
    if s["costs"][cr.COST_KEY.get(test_type or "", "chapter")]["review"] <= 0:
        return False
    return not await db.credit_ledger.find_one({"idem_key": f"review:{attempt_id}", "user_id": user["id"]}, {"_id": 1})


def review_not_paid() -> HTTPException:
    return HTTPException(status_code=402, detail={"code": "review_not_paid", "message": "Pay for the review first"})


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
                                           "ad_reward": s["ad_reward"], "ads_today": ads_today, "ads_cap": s["ad_cap"],
                                           "payments": await flag_on(db, "payments", current_user, *_target(request))})


class AdReward(BaseModel):
    nonce: str = Field(..., min_length=8, max_length=80)
    device_id: Optional[str] = Field(None, max_length=80)  # newer apps: lets the server cap rewards per device across accounts


@router.post("/ad-reward", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("12/minute")
async def ad_reward(request: Request, data: AdReward, current_user: dict = Depends(get_current_active_user)):
    """Credit for a watched rewarded ad. One credit grant per nonce; a daily cap (setting) applies.
    With the `ad_reward_ssv` flag on, the reward waits for AdMob's signed server callback (`/credits/ad-ssv`)."""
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
    v, p = _target(request)
    # One device cannot farm rewards through many accounts: the daily cap also counts per device (setting credit_ad_device_daily_cap,
    # 0 = same as the per-user cap).
    if data.device_id and not already:
        device_cap = int(await get_setting(db, "credit_ad_device_daily_cap", 0, current_user, v, p) or 0) or s["ad_cap"]
        if device_cap > 0 and await db.credit_ledger.count_documents({"type": "ad_reward", "ref.device": data.device_id, "at": {"$gte": since}}) >= device_cap:
            raise HTTPException(status_code=429, detail={"code": "ad_cap_reached", "message": "Daily limit for watching ads reached"})
    # AdMob server-side verification (flag ad_reward_ssv): the reward is paid only after Google's signed callback arrived for this nonce.
    if not already and await flag_on(db, "ad_reward_ssv", current_user, v, p):
        seen = await db.ad_ssv.find_one({"user_id": current_user["id"], "custom_data": data.nonce}, {"_id": 1})
        if not seen:
            raise HTTPException(status_code=409, detail={"code": "ad_pending", "message": "Ad not confirmed yet"})
    balance = await cr.grant(db, current_user["id"], s["ad_reward"], "ad_reward", {"device": data.device_id} if data.device_id else {}, key, "Watched an ad", free_grant=s["free_grant"])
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


@router.get("/ad-ssv", include_in_schema=False)
@limiter.limit("120/minute")
async def ad_ssv_callback(request: Request):
    """Called by Google (AdMob server-side verification) after a user earns a rewarded-ad reward. Public, but only a
    correctly signed query is accepted. Stores one row per transaction; the app's /ad-reward then pays out."""
    from app.utils.admob_ssv import verify_callback
    raw = request.url.query
    params = await verify_callback(raw)
    if not params:
        return JSONResponse(status_code=400, content={"ok": False})
    db = get_database()
    tx = params.get("transaction_id")
    if tx:
        await db.ad_ssv.update_one(
            {"transaction_id": tx},
            {"$setOnInsert": {"transaction_id": tx, "user_id": params.get("user_id"), "custom_data": params.get("custom_data"),
                              "ad_unit": params.get("ad_unit"), "at": datetime.utcnow()}},
            upsert=True)
    return JSONResponse(status_code=200, content={"ok": True})
