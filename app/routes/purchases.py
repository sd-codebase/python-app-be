"""Buying credits: store purchases (Google Play, App Store) and web checkout (Razorpay).

Everything is behind the `payments` flag (and needs `credits`). The apps send the store's purchase id; the server asks the store
whether it is real and paid, then adds the credits once (see app/utils/purchases.py). The app is never trusted for an amount.
Settings: credit_packs (json; prices and per-platform credits), credit_free_grant.
"""
import json
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.routes.credits import _target
from app.routes.feature_flags import flag_on, get_setting
from app.utils import credits as cr
from app.utils import purchases as pu
from app.utils import store_verify as sv
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/purchases", tags=["purchases"])


class StoreBody(BaseModel):
    product_id: str = Field(min_length=1, max_length=100)
    token: str = Field(min_length=5, max_length=4000)  # Google purchase token, or Apple transaction id


class OrderBody(BaseModel):
    pack_id: str = Field(min_length=1, max_length=40)


async def _enabled(db, user: dict, request: Optional[Request]) -> bool:
    v, p = _target(request)
    return await flag_on(db, "payments", user, v, p) and await flag_on(db, "credits", user, v, p)


async def _packs(db, user, request):
    v, p = _target(request)
    return pu.merge_packs(await get_setting(db, "credit_packs", None, user, v, p)), await get_setting(db, "credit_free_grant", cr.DEFAULT_FREE_GRANT, user, v, p)


def _fail(e: pu.PurchaseError) -> HTTPException:
    return HTTPException(status_code=402 if e.code == "not_paid" else 400 if e.code != "not_configured" else 503, detail={"code": e.code, "message": e.message})


@router.get("/packs", response_model=APIResponse[Dict[str, Any]])
async def list_packs(request: Request, current_user: dict = Depends(get_current_active_user)):
    """The packs this app can sell: price and the credits for the caller's platform only (no bonuses from other platforms)."""
    db = get_database()
    if not await _enabled(db, current_user, request):
        return APIResponse(message="OK", data={"enabled": False, "packs": []})
    packs, _ = await _packs(db, current_user, request)
    platform = _target(request)[1] if _target(request)[1] in pu.PLATFORMS else "android"
    return APIResponse(message="OK", data={"enabled": True, "packs": [
        {"id": p["id"], "price": p["price"], "credits": p["credits"][platform], "product_id": (p.get("product_ids") or {}).get(platform, p["id"])} for p in packs]})


async def _store_purchase(request: Request, user: dict, body: StoreBody, provider: str):
    db = get_database()
    if not await _enabled(db, user, request):
        raise HTTPException(status_code=403, detail="Purchases are not available yet.")
    await pu.log_event(db, "request_received", provider, user["id"], None, body.product_id)
    packs, free = await _packs(db, user, request)
    pack = pu.pack_for_product(packs, body.product_id, provider)
    if not pack:
        await pu.log_event(db, "refused", provider, user["id"], None, body.product_id, "unknown product")
        raise HTTPException(status_code=400, detail={"code": "unknown_product", "message": "Unknown product."})
    try:
        if provider == "google":
            txn = (await sv.verify_google(body.product_id, body.token))["txn_id"]
        else:
            txn = (await sv.verify_apple(body.product_id, body.token))["txn_id"]
        await pu.log_event(db, "store_verified", provider, user["id"], txn, body.product_id)
        res = await pu.record_and_grant(db, user["id"], provider, txn, pack, free)
    except pu.PurchaseError as e:
        await pu.log_event(db, "refused", provider, user["id"], None, body.product_id, f"{e.code}: {e.message}")
        raise _fail(e)
    except Exception as e:  # the store could not be reached or answered badly; nothing was credited
        await pu.log_event(db, "error", provider, user["id"], None, body.product_id, repr(e)[:300])
        raise HTTPException(status_code=502, detail={"code": "store_unreachable", "message": "Could not reach the store. Try again in a moment."})
    if provider == "google":
        try:
            await sv.consume_google(body.product_id, body.token)
            await pu.log_event(db, "consumed", provider, user["id"], txn, body.product_id)
        except Exception as e:  # the credits are already added; the app can ask again to finish consuming
            await pu.log_event(db, "consume_failed", provider, user["id"], txn, body.product_id, repr(e)[:300])
    return APIResponse(message="OK", data={"balance": res["balance"], "credits": res["credits"]})


@router.post("/google", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("20/minute")
async def google_purchase(request: Request, body: StoreBody, current_user: dict = Depends(get_current_active_user)):
    return await _store_purchase(request, current_user, body, "google")


@router.post("/apple", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("20/minute")
async def apple_purchase(request: Request, body: StoreBody, current_user: dict = Depends(get_current_active_user)):
    return await _store_purchase(request, current_user, body, "apple")


@router.post("/web/order", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("10/minute")
async def web_order(request: Request, body: OrderBody, current_user: dict = Depends(get_current_active_user)):
    """Starts a web checkout. The amount comes from the pack, never from the browser; the user id travels in the order notes."""
    db = get_database()
    if not await _enabled(db, current_user, request):
        raise HTTPException(status_code=403, detail="Purchases are not available yet.")
    packs, _ = await _packs(db, current_user, request)
    pack = next((p for p in packs if p["id"] == body.pack_id), None)
    if not pack:
        raise HTTPException(status_code=400, detail={"code": "unknown_product", "message": "Unknown pack."})
    try:
        order = await sv.create_razorpay_order(pack["price"], f"{current_user['id'][:20]}-{pack['id']}", {"user_id": current_user["id"], "pack_id": pack["id"]})
    except pu.PurchaseError as e:
        await pu.log_event(db, "refused", "razorpay", current_user["id"], None, pack["id"], f"{e.code}: {e.message}")
        raise _fail(e)
    await pu.log_event(db, "order_created", "razorpay", current_user["id"], order["order_id"], pack["id"], f"Rs {pack['price']}")
    return APIResponse(message="OK", data={**order, "credits": pack["credits"]["web"]})


@router.post("/razorpay/webhook")
async def razorpay_webhook(request: Request):
    """Razorpay tells us a payment was captured. Public, but only a body signed with our webhook secret is believed."""
    raw = await request.body()
    db = get_database()
    if not sv.razorpay_signature_ok(raw, request.headers.get("x-razorpay-signature", "")):
        await pu.log_event(db, "webhook_bad_signature", "razorpay", None, None, None, f"{len(raw)} bytes")
        raise HTTPException(status_code=400, detail="Bad signature")
    event = json.loads(raw)
    if event.get("event") != "payment.captured":
        await pu.log_event(db, "webhook_other_event", "razorpay", None, None, None, str(event.get("event")))
        return {"ok": True}
    pay = event["payload"]["payment"]["entity"]
    notes = pay.get("notes") or {}
    await pu.log_event(db, "webhook_captured", "razorpay", notes.get("user_id"), pay.get("id"), notes.get("pack_id"), f"order {pay.get('order_id')}")
    user = await db.users.find_one({"id": notes.get("user_id")}, {"_id": 0, "id": 1})
    packs, free = await _packs(db, user or {}, None)
    pack = next((p for p in packs if p["id"] == notes.get("pack_id")), None)
    if not user or not pack or pay.get("amount") != pack["price"] * 100 or pay.get("currency") != "INR":
        await pu.log_event(db, "webhook_ignored", "razorpay", notes.get("user_id"), pay.get("id"), notes.get("pack_id"), "user, pack or amount does not match")
        return {"ok": True, "ignored": True}  # 200 so Razorpay stops retrying; amounts that do not match the pack are never credited
    await pu.record_and_grant(db, user["id"], "razorpay", pay["id"], pack, free)
    return {"ok": True}
