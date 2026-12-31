"""Buying credits: store purchases (Google Play, App Store) and web checkout (PhonePe).

Everything is behind the `payments` flag (and needs `credits`). The apps send the store's purchase id; the server asks the store
whether it is real and paid, then adds the credits once (see app/utils/purchases.py). The app is never trusted for an amount.
Settings: credit_packs (json; prices and per-platform credits), credit_free_grant.
"""
import json
from datetime import datetime
from typing import Any, Dict, Optional
from uuid import uuid4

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
from app.config import settings
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/purchases", tags=["purchases"])


class StoreBody(BaseModel):
    product_id: str = Field(min_length=1, max_length=100)
    token: str = Field(min_length=5, max_length=4000)  # Google purchase token, or Apple transaction id


class OrderBody(BaseModel):
    pack_id: str = Field(min_length=1, max_length=40)
    gateway: Optional[str] = Field(None, pattern="^(phonepe|razorpay)$")  # which web gateway; the first one switched on when left out


class RazorpayConfirm(BaseModel):
    merchant_order_id: str = Field(min_length=5, max_length=63, pattern=r"^[A-Za-z0-9_-]+$")
    payment_id: str = Field(min_length=5, max_length=80)
    signature: str = Field(min_length=10, max_length=200)


async def _enabled(db, user: dict, request: Optional[Request]) -> bool:
    v, p = _target(request)
    return await flag_on(db, "payments", user, v, p) and await flag_on(db, "credits", user, v, p)


async def _packs(db, user, request):
    v, p = _target(request)
    return pu.merge_packs(await get_setting(db, "credit_packs", None, user, v, p)), await get_setting(db, "credit_free_grant", cr.DEFAULT_FREE_GRANT, user, v, p)


async def _gateways(db, user, request) -> list:
    """Web gateways switched on in the admin (setting `web_gateways`), in a fixed order."""
    v, p = _target(request)
    on = pu.merge_gateways(await get_setting(db, "web_gateways", None, user, v, p))
    return [g for g in pu.GATEWAYS if on[g]]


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
    return APIResponse(message="OK", data={"enabled": True, "gateways": await _gateways(db, current_user, request), "packs": [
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


class ConfirmBody(BaseModel):
    merchant_order_id: str = Field(min_length=5, max_length=63, pattern=r"^[A-Za-z0-9_-]+$")


@router.post("/web/order", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("10/minute")
async def web_order(request: Request, body: OrderBody, current_user: dict = Depends(get_current_active_user)):
    """Starts a web checkout. The amount comes from the pack, never from the browser. The order is remembered (web_orders) so the
    payment can later be matched to this student and this pack only by our own record, not by anything the browser or a webhook says."""
    db = get_database()
    if not await _enabled(db, current_user, request):
        raise HTTPException(status_code=403, detail="Purchases are not available yet.")
    packs, _ = await _packs(db, current_user, request)
    pack = next((p for p in packs if p["id"] == body.pack_id), None)
    if not pack:
        raise HTTPException(status_code=400, detail={"code": "unknown_product", "message": "Unknown pack."})
    enabled = await _gateways(db, current_user, request)
    gateway = body.gateway or (enabled[0] if enabled else None)
    if not gateway or gateway not in enabled:
        raise HTTPException(status_code=403, detail={"code": "gateway_off", "message": "Online payments are not available right now."})
    if gateway == "phonepe" and not settings.web_app_url:
        raise HTTPException(status_code=503, detail={"code": "not_configured", "message": "Online payments are not set up yet."})
    oid = "ord_" + uuid4().hex
    try:
        order = (await sv.create_phonepe_order(pack["price"], oid, f"{settings.web_app_url.rstrip('/')}/?pay={oid}") if gateway == "phonepe"
                 else await sv.create_razorpay_order(pack["price"], oid))
    except pu.PurchaseError as e:
        await pu.log_event(db, "refused", gateway, current_user["id"], oid, pack["id"], f"{e.code}: {e.message}")
        raise _fail(e)
    except Exception as e:
        await pu.log_event(db, "error", gateway, current_user["id"], oid, pack["id"], repr(e)[:300])
        raise HTTPException(status_code=502, detail={"code": "gateway_unreachable", "message": "Could not reach the payment service. Try again in a moment."})
    await db.web_orders.create_index("merchant_order_id", unique=True)
    await db.web_orders.insert_one({"merchant_order_id": oid, "gateway": gateway, "user_id": current_user["id"], "pack_id": pack["id"], "price": pack["price"],
                                    "phonepe_order_id": order.get("order_id"), "razorpay_order_id": order.get("razorpay_order_id"), "created_at": datetime.utcnow()})
    await db.web_orders.create_index("razorpay_order_id", sparse=True)
    await pu.log_event(db, "order_created", gateway, current_user["id"], oid, pack["id"], f"Rs {pack['price']}")
    data = {"gateway": gateway, "merchant_order_id": oid, "credits": pack["credits"]["web"]}
    data.update({"redirect_url": order["redirect_url"]} if gateway == "phonepe" else {"razorpay": {k: order[k] for k in ("razorpay_order_id", "amount", "currency", "key_id")}})
    return APIResponse(message="OK", data=data)


async def settle_web_order(db, oid: str, free: int, source: str) -> Dict[str, Any]:
    """Ask PhonePe what happened to our order and add the credits once if it is paid. Used by the return page and by the webhook,
    so a lost webhook or a closed browser tab never loses a payment."""
    order = await db.web_orders.find_one({"merchant_order_id": oid}, {"_id": 0})
    if order and order.get("gateway", "phonepe") != "phonepe":
        order = None
    if not order:
        await pu.log_event(db, "settle_unknown_order", "phonepe", None, oid, None, source)
        raise pu.PurchaseError("invalid_purchase", "This payment was not found.")
    packs, _ = await _packs(db, {"id": order["user_id"]}, None)
    pack = next((p for p in packs if p["id"] == order["pack_id"]), None)
    st = await sv.phonepe_order_status(oid)
    await pu.log_event(db, "status_checked", "phonepe", order["user_id"], oid, order["pack_id"], f"{source}: {st.get('state')}")
    if st.get("state") == "FAILED":
        return {"state": "FAILED"}
    if st.get("state") != "COMPLETED":
        return {"state": "PENDING"}
    if not pack or int(st.get("amount") or 0) != order["price"] * 100:  # paid amount must equal what we asked for
        await pu.log_event(db, "refused", "phonepe", order["user_id"], oid, order["pack_id"], f"amount mismatch: paid {st.get('amount')} paise, order {order['price']} rupees")
        raise pu.PurchaseError("amount_mismatch", "The paid amount does not match the order. Please contact support.")
    res = await pu.record_and_grant(db, order["user_id"], "phonepe", oid, pack, free)
    return {"state": "COMPLETED", "balance": res["balance"], "credits": res["credits"]}


@router.post("/web/confirm", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("30/minute")
async def web_confirm(request: Request, body: ConfirmBody, current_user: dict = Depends(get_current_active_user)):
    """The student came back from the payment page. Works only for the student who started that order."""
    db = get_database()
    order = await db.web_orders.find_one({"merchant_order_id": body.merchant_order_id}, {"_id": 0, "user_id": 1})
    if not order or order["user_id"] != current_user["id"]:
        raise HTTPException(status_code=404, detail={"code": "invalid_purchase", "message": "This payment was not found."})
    _, free = await _packs(db, current_user, request)
    try:
        return APIResponse(message="OK", data=await settle_web_order(db, body.merchant_order_id, free, "return_page"))
    except pu.PurchaseError as e:
        raise _fail(e)
    except Exception as e:
        await pu.log_event(db, "error", "phonepe", current_user["id"], body.merchant_order_id, None, repr(e)[:300])
        raise HTTPException(status_code=502, detail={"code": "gateway_unreachable", "message": "Could not check the payment yet. Open Buy credits again in a minute."})


@router.post("/phonepe/webhook")
async def phonepe_webhook(request: Request):
    """PhonePe tells us an order finished. Public, so first the Authorization header must match our webhook credentials, and then
    the body is NOT trusted either: we ask PhonePe for the order status before adding anything."""
    db = get_database()
    raw = await request.body()
    if not sv.phonepe_webhook_ok(request.headers.get("authorization", "")):
        await pu.log_event(db, "webhook_bad_signature", "phonepe", None, None, None, f"{len(raw)} bytes")
        raise HTTPException(status_code=401, detail="Bad credentials")
    try:
        event = json.loads(raw)
        oid = event["payload"]["merchantOrderId"]
    except Exception:
        await pu.log_event(db, "webhook_other_event", "phonepe", None, None, None, "unreadable body")
        return {"ok": True}
    await pu.log_event(db, "webhook_received", "phonepe", None, oid, None, str(event.get("event")))
    if event.get("event") != "checkout.order.completed":
        return {"ok": True}
    _, free = await _packs(db, {}, None)
    try:
        await settle_web_order(db, oid, free, "webhook")
    except pu.PurchaseError as e:
        await pu.log_event(db, "webhook_ignored", "phonepe", None, oid, None, f"{e.code}: {e.message}")
    except Exception as e:
        await pu.log_event(db, "error", "phonepe", None, oid, None, repr(e)[:300])
        raise HTTPException(status_code=500, detail="Try again")  # not 2xx, so PhonePe retries
    return {"ok": True}


async def settle_razorpay(db, order: dict, payment_id: str, free: int, source: str) -> Dict[str, Any]:
    """Ask Razorpay about the payment itself: it must be captured, belong to OUR order, and be for exactly the pack's price."""
    oid = order["merchant_order_id"]
    packs, _ = await _packs(db, {"id": order["user_id"]}, None)
    pack = next((p for p in packs if p["id"] == order["pack_id"]), None)
    pay = await sv.razorpay_payment(payment_id)
    await pu.log_event(db, "status_checked", "razorpay", order["user_id"], payment_id, order["pack_id"], f"{source}: {pay.get('status')}")
    if pay.get("status") == "failed":
        return {"state": "FAILED"}
    if pay.get("status") != "captured":
        return {"state": "PENDING"}
    if not pack or pay.get("order_id") != order.get("razorpay_order_id") or pay.get("currency") != "INR" or int(pay.get("amount") or 0) != order["price"] * 100:
        await pu.log_event(db, "refused", "razorpay", order["user_id"], payment_id, order["pack_id"], f"mismatch: order {pay.get('order_id')}, paid {pay.get('amount')} paise, expected Rs {order['price']}")
        raise pu.PurchaseError("amount_mismatch", "The paid amount does not match the order. Please contact support.")
    res = await pu.record_and_grant(db, order["user_id"], "razorpay", payment_id, pack, free)
    return {"state": "COMPLETED", "balance": res["balance"], "credits": res["credits"]}


@router.post("/web/confirm-razorpay", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("30/minute")
async def confirm_razorpay(request: Request, body: RazorpayConfirm, current_user: dict = Depends(get_current_active_user)):
    """The Razorpay window finished. The signature it returned is checked, then Razorpay itself is asked about the payment."""
    db = get_database()
    order = await db.web_orders.find_one({"merchant_order_id": body.merchant_order_id}, {"_id": 0})
    if not order or order["user_id"] != current_user["id"] or order.get("gateway") != "razorpay":
        raise HTTPException(status_code=404, detail={"code": "invalid_purchase", "message": "This payment was not found."})
    if not sv.razorpay_checkout_signature_ok(order["razorpay_order_id"], body.payment_id, body.signature):
        await pu.log_event(db, "refused", "razorpay", current_user["id"], body.payment_id, order["pack_id"], "bad checkout signature")
        raise HTTPException(status_code=400, detail={"code": "bad_signature", "message": "The payment could not be verified."})
    _, free = await _packs(db, current_user, request)
    try:
        return APIResponse(message="OK", data=await settle_razorpay(db, order, body.payment_id, free, "checkout"))
    except pu.PurchaseError as e:
        raise _fail(e)
    except Exception as e:
        await pu.log_event(db, "error", "razorpay", current_user["id"], body.payment_id, None, repr(e)[:300])
        raise HTTPException(status_code=502, detail={"code": "gateway_unreachable", "message": "Could not check the payment yet. Open Buy credits again in a minute."})


@router.post("/razorpay/webhook")
async def razorpay_webhook(request: Request):
    """Razorpay says a payment was captured. Signed with our webhook secret, and still checked with Razorpay before any credit."""
    db = get_database()
    raw = await request.body()
    if not sv.razorpay_webhook_ok(raw, request.headers.get("x-razorpay-signature", "")):
        await pu.log_event(db, "webhook_bad_signature", "razorpay", None, None, None, f"{len(raw)} bytes")
        raise HTTPException(status_code=400, detail="Bad signature")
    try:
        event = json.loads(raw)
        ent = event["payload"]["payment"]["entity"]
    except Exception:
        return {"ok": True}
    await pu.log_event(db, "webhook_received", "razorpay", None, ent.get("id"), None, str(event.get("event")))
    if event.get("event") != "payment.captured":
        return {"ok": True}
    order = await db.web_orders.find_one({"razorpay_order_id": ent.get("order_id"), "gateway": "razorpay"}, {"_id": 0})
    if not order:
        # Pro subscription orders (collection sub_orders, app/routes/subscriptions.py)
        from app.routes.subscriptions import settle_from_webhook
        try:
            if ent.get("order_id") and ent.get("id") and await settle_from_webhook(db, ent["order_id"], ent["id"]):
                return {"ok": True}
        except Exception as e:
            await pu.log_event(db, "error", "razorpay", None, ent.get("id"), None, repr(e)[:300])
            raise HTTPException(status_code=500, detail="Try again")
        await pu.log_event(db, "webhook_ignored", "razorpay", None, ent.get("id"), None, "no matching order")
        return {"ok": True}
    _, free = await _packs(db, {}, None)
    try:
        await settle_razorpay(db, order, ent["id"], free, "webhook")
    except pu.PurchaseError as e:
        await pu.log_event(db, "webhook_ignored", "razorpay", order["user_id"], ent.get("id"), None, f"{e.code}: {e.message}")
    except Exception as e:
        await pu.log_event(db, "error", "razorpay", order["user_id"], ent.get("id"), None, repr(e)[:300])
        raise HTTPException(status_code=500, detail="Try again")
    return {"ok": True}
