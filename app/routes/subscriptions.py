"""Pro subscriptions (flag `subscriptions`, default OFF): plans, trial, Play one-time purchases, web (Razorpay) checkout with
App Store purchases on iPhone (flag `subscriptions_ios` too), optional partner codes, the public plan list / code check for the /join page, and the Portal API used by the partners service.

Settings (admin): sub_plans (json), sub_trial_days_early (10), sub_trial_days (5), sub_early_bird_until (ISO, "" = none).
Env: PARTNERS_API_URL, PARTNERS_INTERNAL_KEY, PORTAL_API_KEY. Logic and storage: app/utils/subscriptions.py; prices: app/utils/sub_plans.py.
"""
import hmac
import re
import time
from collections import defaultdict, deque
from datetime import datetime
from typing import Any, Deque, Dict, Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.utils import purchases as pu
from app.utils import store_verify as sv
from app.utils import sub_plans as sp
from app.utils import subscriptions as su
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/subscriptions", tags=["subscriptions"])
public_router = APIRouter(prefix="/public", tags=["subscriptions"])
portal_router = APIRouter(prefix="/portal", tags=["subscriptions"])
internal_router = APIRouter(prefix="/internal/subscriptions", tags=["subscriptions"])

CODE_RE = r"^[A-Za-z0-9]{4,16}$"


class PlayBody(BaseModel):
    product_id: str = Field(min_length=1, max_length=100)
    token: str = Field(min_length=5, max_length=4000)


class AppleBody(BaseModel):
    product_id: str = Field(min_length=1, max_length=100)
    transaction_id: str = Field(min_length=1, max_length=40, pattern=r"^\d+$")


class AppleNotification(BaseModel):
    signedPayload: str = Field(min_length=20, max_length=200_000)


class WebOrderBody(BaseModel):
    plan_id: str = Field(pattern="^(m1|m3|m6|y1)$")
    code: Optional[str] = Field(None, max_length=16)


class RazorpayConfirm(BaseModel):
    merchant_order_id: str = Field(min_length=5, max_length=63, pattern=r"^[A-Za-z0-9_-]+$")
    payment_id: str = Field(min_length=5, max_length=80)
    signature: str = Field(min_length=10, max_length=200)


class CodeBody(BaseModel):
    code: str = Field(min_length=1, max_length=40)


class RegisterPro(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    phone: str = Field(pattern=r"^[6-9]\d{9}$")
    plan_id: str = Field(pattern="^(m1|m3|m6|y1)$")
    seat_id: str = Field(min_length=4, max_length=60)
    confirm_existing: bool = False


def _err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})


async def _need_on(db, user, request) -> None:
    if not await su.subs_on(db, user, request):
        raise _err(403, "not_available", "Not available yet.")


def _norm_code(code: Optional[str]) -> str:
    return (code or "").strip().upper()


def _code_ok(code: str) -> bool:
    return bool(re.match(CODE_RE, code))


def _plans_for(request: Request, plans):
    """iPhone gets this app's App Store product ids (bundle-id prefixed); everyone else the plain Play ids."""
    if su.target(request)[1] == "ios" and settings.apple_bundle_id:
        return [{**p, "product_id": sp.apple_product_id(p["product_id"], settings.apple_bundle_id)} for p in plans]
    return plans


# ---- the apps ---------------------------------------------------------------------------------------------------
@router.get("/me", response_model=APIResponse[Dict[str, Any]])
async def my_subscription(request: Request, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    if not await su.subs_on(db, current_user, request):
        return APIResponse(message="OK", data={"enabled": False})
    uid = su.account_id(current_user)
    user = await db.users.find_one({"id": uid}, {"_id": 0}) or current_user
    conf = await su.load_config(db, user, request)
    pro = su.is_pro(user)
    trial_available = not user.get("trial_used_at") and conf["trial_days"] > 0
    return APIResponse(message="OK", data={
        "enabled": True,
        "pro": pro,
        "pro_until": su.iso(user.get("pro_until")),
        "source": await su.current_source(db, user),
        "trial": {"available": trial_available, "days": conf["trial_days"]},
        "early_bird": su.early_bird_block(conf),
        "offer_card": {"show": bool(trial_available and not pro and not user.get("offer_dismissed_at"))},
        "plans": _plans_for(request, sp.public_plans(conf["plans"], conf["early"])),
        "history": await su.history(db, uid),
        "apple_account_token": su.apple_account_token(uid),
    })


@router.post("/trial/start", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("10/minute")
async def start_trial(request: Request, current_user: dict = Depends(get_current_active_user)):
    """One trial per user per app; its length comes from the settings (early-bird length while the early bird runs)."""
    db = get_database()
    await _need_on(db, current_user, request)
    uid = su.account_id(current_user)
    conf = await su.load_config(db, current_user, request)
    if conf["trial_days"] <= 0:
        raise _err(409, "trial_used", "The free trial is not available.")
    user = await db.users.find_one({"id": uid}, {"_id": 0, "trial_used_at": 1}) or {}
    if user.get("trial_used_at"):
        raise _err(409, "trial_used", "The free trial was already used.")
    # txn_id trial:<user> makes the trial a once-only grant even for two taps at the same moment
    res = await su.grant(db, uid, "trial", conf["trial_days"], "trial", txn_id=f"trial:{uid}")
    await db.users.update_one({"id": uid, "trial_used_at": None}, {"$set": {"trial_used_at": datetime.utcnow()}})
    if res["already"]:
        raise _err(409, "trial_used", "The free trial was already used.")
    return APIResponse(message="OK", data={"pro": True, "pro_until": su.iso(res["pro_until"]), "days": conf["trial_days"]})


@router.post("/offer/dismiss", response_model=APIResponse[Dict[str, Any]])
async def dismiss_offer(request: Request, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    await _need_on(db, current_user, request)
    await db.users.update_one({"id": su.account_id(current_user), "offer_dismissed_at": None}, {"$set": {"offer_dismissed_at": datetime.utcnow()}})
    return APIResponse(message="OK", data={"ok": True})


@router.post("/play", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("20/minute")
async def play_purchase(request: Request, body: PlayBody, current_user: dict = Depends(get_current_active_user)):
    """A Play one-time product (pro_1m, pro_3m, pro_6m, pro_1y, pro_1y_early). Google is asked whether it is paid; the days
    are added once per Google order (a retry or a replay changes nothing), then the purchase is consumed."""
    db = get_database()
    await _need_on(db, current_user, request)
    uid = su.account_id(current_user)
    plan_id = sp.plan_for_product(body.product_id)
    if not plan_id:
        raise _err(400, "unknown_product", "Unknown product.")
    conf = await su.load_config(db, current_user, request)
    plan = sp.plan_by_id(conf["plans"], plan_id)
    await pu.log_event(db, "sub_request_received", "google", uid, None, body.product_id)
    try:
        txn = (await sv.verify_google(body.product_id, body.token))["txn_id"]
        await pu.log_event(db, "sub_store_verified", "google", uid, txn, body.product_id)
        amount = sp.sell_price(plan, body.product_id == sp.EARLY_PRODUCT_ID)
        res = await su.grant(db, uid, plan_id, plan["days"], "play", txn_id=txn, amount=amount)
    except pu.PurchaseError as e:
        await pu.log_event(db, "sub_refused", "google", uid, None, body.product_id, f"{e.code}: {e.message}")
        raise _err(402 if e.code == "not_paid" else 503 if e.code == "not_configured" else 400, e.code, e.message)
    except su.GrantError as e:
        await pu.log_event(db, "sub_refused", "google", uid, None, body.product_id, f"{e.code}: {e.message}")
        raise _err(409 if e.code == "already_used" else 400, e.code, e.message)
    except Exception as e:
        await pu.log_event(db, "error", "google", uid, None, body.product_id, repr(e)[:300])
        raise _err(502, "store_unreachable", "Could not reach the store. Try again in a moment.")
    await db.subscriptions.update_one({"txn_id": txn}, {"$set": {"purchase_token": body.token, "product_id": body.product_id}})  # for refunds/voids
    await pu.log_event(db, "sub_granted", "google", uid, txn, body.product_id, f"{plan_id}, already={res['already']}")
    try:
        await sv.consume_google(body.product_id, body.token)
        await pu.log_event(db, "consumed", "google", uid, txn, body.product_id)
    except Exception as e:  # Pro is already granted; the app can call again to finish consuming
        await pu.log_event(db, "consume_failed", "google", uid, txn, body.product_id, repr(e)[:300])
    return APIResponse(message="OK", data={"pro": True, "pro_until": su.iso(res["pro_until"]), "plan_id": plan_id, "already": res["already"]})


@router.post("/apple", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("20/minute")
async def apple_purchase(request: Request, body: AppleBody, current_user: dict = Depends(get_current_active_user)):
    """An App Store non-renewing subscription (<bundle id>.pro_1m, .pro_3m, .pro_6m, .pro_1y, .pro_1y_early) bought on iPhone. Apple is asked
    about the transaction; the days are added once per Apple transaction (a retry or a replay changes nothing). The app
    finishes the transaction with Apple only after this returns."""
    db = get_database()
    await _need_on(db, current_user, request)
    uid = su.account_id(current_user)
    base = sp.apple_base_product(body.product_id, settings.apple_bundle_id)
    plan_id = sp.plan_for_product(base) if base else None
    if not plan_id:
        raise _err(400, "unknown_product", "Unknown product.")
    conf = await su.load_config(db, current_user, request)
    plan = sp.plan_by_id(conf["plans"], plan_id)
    await pu.log_event(db, "sub_request_received", "apple", uid, body.transaction_id, body.product_id)
    try:
        v = await sv.verify_apple_pro(body.product_id, body.transaction_id, su.apple_account_token(uid))
        txn = v["txn_id"]
        await pu.log_event(db, "sub_store_verified", "apple", uid, txn, body.product_id, v["environment"])
        amount = sp.sell_price(plan, base == sp.EARLY_PRODUCT_ID)
        res = await su.grant(db, uid, plan_id, plan["days"], "apple", txn_id=txn, amount=amount)
    except pu.PurchaseError as e:
        await pu.log_event(db, "sub_refused", "apple", uid, body.transaction_id, body.product_id, f"{e.code}: {e.message}")
        raise _err(402 if e.code == "not_paid" else 503 if e.code == "not_configured" else 400, e.code, e.message)
    except su.GrantError as e:
        await pu.log_event(db, "sub_refused", "apple", uid, body.transaction_id, body.product_id, f"{e.code}: {e.message}")
        raise _err(409 if e.code == "already_used" else 400, e.code, e.message)
    except Exception as e:
        await pu.log_event(db, "error", "apple", uid, body.transaction_id, body.product_id, repr(e)[:300])
        raise _err(502, "store_unreachable", "Could not reach the store. Try again in a moment.")
    await db.subscriptions.update_one({"txn_id": txn}, {"$set": {"product_id": body.product_id, "environment": v["environment"]}})
    await pu.log_event(db, "sub_granted", "apple", uid, txn, body.product_id, f"{plan_id}, already={res['already']}")
    return APIResponse(message="OK", data={"pro": True, "pro_until": su.iso(res["pro_until"]), "plan_id": plan_id, "already": res["already"]})


APPLE_VOID_TYPES = {"REFUND", "REVOKE"}


@router.post("/apple/notify")
@limiter.limit("120/minute")
async def apple_notification(request: Request, body: AppleNotification):
    """App Store Server Notifications V2 (URL set in App Store Connect > App Information). Only refunds and revokes matter:
    the payload is NOT trusted; its transaction id is looked up with Apple again and Pro ends only if Apple's own record
    shows it revoked. Answers 200 for anything else so Apple stops retrying; 503 when Apple cannot be asked (Apple retries)."""
    from jose import jwt as jose_jwt
    try:
        claims = jose_jwt.get_unverified_claims(body.signedPayload)
    except Exception:
        return JSONResponse(status_code=400, content={"code": "bad_payload"})
    ntype = str(claims.get("notificationType") or "")
    if ntype not in APPLE_VOID_TYPES:
        return {"ok": True, "ignored": ntype}
    try:
        info = jose_jwt.get_unverified_claims((claims.get("data") or {}).get("signedTransactionInfo") or "")
        txn_id = str(info.get("transactionId") or "")
    except Exception:
        return JSONResponse(status_code=400, content={"code": "bad_payload"})
    if not txn_id.isdigit():
        return {"ok": True, "ignored": "no transaction"}
    db = get_database()
    try:
        t = await sv.apple_transaction(txn_id)
    except pu.PurchaseError as e:
        if e.code == "not_configured":
            return JSONResponse(status_code=503, content={"code": e.code})
        return {"ok": True, "ignored": "unknown transaction"}
    except Exception as e:
        await pu.log_event(db, "error", "apple", None, txn_id, None, "notify: " + repr(e)[:280])
        return JSONResponse(status_code=503, content={"code": "store_unreachable"})
    if t.get("bundleId") != settings.apple_bundle_id or not t.get("revocationDate"):
        return {"ok": True, "ignored": "not revoked"}
    uid = await su.void_apple(db, txn_id, f"{ntype}:{t.get('revocationReason')}")
    await pu.log_event(db, "sub_voided" if uid else "void_no_match", "apple", uid, txn_id, t.get("productId"), ntype)
    return {"ok": True, "voided": bool(uid)}


@router.post("/google/notify")
@limiter.limit("300/minute")
async def google_notification(request: Request, authorization: Optional[str] = Header(None)):
    """Google Play real-time developer notifications, pushed by Cloud Pub/Sub (topic set in Play Console > Monetization setup).
    Only pushes signed by Google for our push URL and service account are accepted. Refunds/voids end that purchase's Pro once
    Google confirms them; every notice is logged (payment_events) whether or not payments are switched on. 200 = handled
    (Pub/Sub stops retrying); 503 = Google could not be asked, Pub/Sub retries."""
    import base64
    import json
    db = get_database()
    try:
        await sv.verify_pubsub_push(authorization or "")
    except pu.PurchaseError as e:
        if e.code == "not_configured":
            return JSONResponse(status_code=503, content={"code": e.code})
        await pu.log_event(db, "rtdn_rejected", "google", None, None, None, e.message[:200])
        return JSONResponse(status_code=401, content={"code": "unauthorized"})
    except Exception as e:
        await pu.log_event(db, "error", "google", None, None, None, "rtdn auth: " + repr(e)[:280])
        return JSONResponse(status_code=503, content={"code": "store_unreachable"})
    try:
        body = await request.json()
        note = json.loads(base64.b64decode((body.get("message") or {}).get("data") or ""))
        assert isinstance(note, dict)
    except Exception:
        await pu.log_event(db, "rtdn_bad_message", "google", None, None, None, None)
        return {"ok": True, "ignored": "bad message"}  # 200: a malformed message will not get better on retry
    try:
        out = await su.handle_google_notice(db, note)
    except Exception as e:
        await pu.log_event(db, "error", "google", None, None, None, "rtdn: " + repr(e)[:290])
        return JSONResponse(status_code=503, content={"code": "store_unreachable"})
    return {"ok": True, **out}


# ---- web checkout (Razorpay) --------------------------------------------------------------------------------------
async def resolve_price(conf: Dict[str, Any], plan_id: str, code: str, ip: Optional[str] = None) -> Dict[str, Any]:
    """{plan, price, code_applied, partner_id}. A code needs m6/y1 and the code's own period must be this plan.
    The code price is this app's `sub_plans` code price (the partners service only says whether the code is valid and for which period)."""
    plan = sp.plan_by_id(conf["plans"], plan_id)
    if not code:
        return {"plan": plan, "price": sp.sell_price(plan, conf["early"]), "code_applied": False, "partner_id": None}
    if plan_id not in sp.CODE_PLANS:
        raise _err(400, "code_not_allowed", "Codes work only for the 6-month and 1-year plans.")
    check = await su.partners_check_code(code, conf["plans"], ip)
    if not check.get("valid"):
        raise _err(400, "invalid_code", "This code is not valid.", reason=check.get("reason") or "invalid")
    if check["plan_id"] != plan_id:
        raise _err(400, "code_plan_mismatch", "This code is for a different plan.", plan_id=check["plan_id"])
    return {"plan": plan, "price": plan["code"], "code_applied": True, "partner_id": check.get("partner_id")}


@router.post("/web/order", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("10/minute")
async def web_order(request: Request, body: WebOrderBody, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    await _need_on(db, current_user, request)
    uid = su.account_id(current_user)
    code = _norm_code(body.code)
    if code and not _code_ok(code):
        raise _err(400, "invalid_code", "This code is not valid.", reason="invalid")
    conf = await su.load_config(db, current_user, request)
    picked = await resolve_price(conf, body.plan_id, code, su.client_ip(request))
    oid = "sub_" + uuid4().hex
    try:
        order = await sv.create_razorpay_order(picked["price"], oid)
    except pu.PurchaseError as e:
        await pu.log_event(db, "sub_refused", "razorpay", uid, oid, body.plan_id, f"{e.code}: {e.message}")
        raise _err(503 if e.code == "not_configured" else 400, e.code, e.message)
    except Exception as e:
        await pu.log_event(db, "error", "razorpay", uid, oid, body.plan_id, repr(e)[:300])
        raise _err(502, "gateway_unreachable", "Could not reach the payment service. Try again in a moment.")
    await su.ensure_indexes(db)
    await db.sub_orders.insert_one({"merchant_order_id": oid, "gateway": "razorpay", "user_id": uid, "plan_id": body.plan_id,
                                    "days": picked["plan"]["days"], "price": picked["price"], "code": code or None,
                                    "partner_id": picked["partner_id"], "razorpay_order_id": order["razorpay_order_id"],
                                    "status": "created", "created_at": datetime.utcnow()})
    await pu.log_event(db, "sub_order_created", "razorpay", uid, oid, body.plan_id, f"Rs {picked['price']}" + (f", code {code}" if code else ""))
    plan_out = next(p for p in sp.public_plans(conf["plans"], conf["early"]) if p["id"] == body.plan_id)
    return APIResponse(message="OK", data={
        "merchant_order_id": oid,
        "razorpay": {"key_id": order["key_id"], "order_id": order["razorpay_order_id"], "amount": order["amount"], "currency": order.get("currency", "INR")},
        "plan": plan_out,
        "price": picked["price"],
        "code_applied": picked["code_applied"],
    })


async def settle_sub_order(db, order: dict, payment_id: str, source: str) -> Dict[str, Any]:
    """Ask Razorpay about the payment: captured, for OUR order, INR, exactly our price. Then Pro once per payment id, and
    a code sale is reported to the partners service (retried on every later confirm/webhook until it is accepted)."""
    oid = order["merchant_order_id"]
    pay = await sv.razorpay_payment(payment_id)
    await pu.log_event(db, "sub_status_checked", "razorpay", order["user_id"], payment_id, order["plan_id"], f"{source}: {pay.get('status')}")
    if pay.get("status") == "failed":
        return {"state": "FAILED"}
    if pay.get("status") != "captured":
        return {"state": "PENDING"}
    if pay.get("order_id") != order.get("razorpay_order_id") or pay.get("currency") != "INR" or int(pay.get("amount") or 0) != order["price"] * 100:
        await pu.log_event(db, "sub_refused", "razorpay", order["user_id"], payment_id, order["plan_id"],
                           f"mismatch: order {pay.get('order_id')}, paid {pay.get('amount')} paise, expected Rs {order['price']}")
        raise pu.PurchaseError("amount_mismatch", "The paid amount does not match the order. Please contact support.")
    res = await su.grant(db, order["user_id"], order["plan_id"], order["days"], "web", txn_id=payment_id, amount=order["price"],
                         code=order.get("code"), partner_id=order.get("partner_id"))
    await db.sub_orders.update_one({"merchant_order_id": oid}, {"$set": {"status": "paid", "payment_id": payment_id}})
    await pu.log_event(db, "sub_granted", "razorpay", order["user_id"], payment_id, order["plan_id"], f"{source}, already={res['already']}")
    if order.get("code"):
        fresh = await db.sub_orders.find_one({"merchant_order_id": oid}, {"_id": 0, "sale_reported": 1})
        if not (fresh or {}).get("sale_reported"):
            conf = await su.load_config(db, {"id": order["user_id"]}, None)
            ok = await su.partners_report_sale(payment_id, order["plan_id"], order["code"], order["price"], conf["plans"])
            if ok:
                await db.sub_orders.update_one({"merchant_order_id": oid}, {"$set": {"sale_reported": True}})
            await pu.log_event(db, "sale_reported" if ok else "sale_report_failed", "partners", order["user_id"], payment_id, order["plan_id"], order["code"])
    return {"state": "COMPLETED", "pro": True, "pro_until": su.iso(res["pro_until"]), "plan_id": order["plan_id"]}


@router.post("/web/confirm-razorpay", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("30/minute")
async def confirm_razorpay(request: Request, body: RazorpayConfirm, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    uid = su.account_id(current_user)
    order = await db.sub_orders.find_one({"merchant_order_id": body.merchant_order_id}, {"_id": 0})
    if not order or order["user_id"] != uid:
        raise _err(404, "invalid_purchase", "This payment was not found.")
    if not sv.razorpay_checkout_signature_ok(order["razorpay_order_id"], body.payment_id, body.signature):
        await pu.log_event(db, "sub_refused", "razorpay", uid, body.payment_id, order["plan_id"], "bad checkout signature")
        raise _err(400, "bad_signature", "The payment could not be verified.")
    try:
        return APIResponse(message="OK", data=await settle_sub_order(db, order, body.payment_id, "checkout"))
    except pu.PurchaseError as e:
        raise _err(400, e.code, e.message)
    except su.GrantError as e:
        raise _err(409, e.code, e.message)
    except Exception as e:
        await pu.log_event(db, "error", "razorpay", uid, body.payment_id, None, repr(e)[:300])
        raise _err(502, "gateway_unreachable", "Could not check the payment yet. Try again in a minute.")


async def settle_from_webhook(db, razorpay_order_id: str, payment_id: str) -> bool:
    """Called by the existing Razorpay webhook (app/routes/purchases.py) when the order is not a credits order.
    Returns False when no subscription order matches. Errors other than a refusal propagate (so Razorpay retries)."""
    order = await db.sub_orders.find_one({"razorpay_order_id": razorpay_order_id}, {"_id": 0})
    if not order:
        return False
    try:
        await settle_sub_order(db, order, payment_id, "webhook")
    except (pu.PurchaseError, su.GrantError) as e:
        await pu.log_event(db, "webhook_ignored", "razorpay", order["user_id"], payment_id, order["plan_id"], f"{e.code}: {e.message}")
    return True


# ---- public (the /join page) ----------------------------------------------------------------------------------
@public_router.get("/plans", response_model=APIResponse[Dict[str, Any]])
@limiter.limit("60/minute")
async def public_plans(request: Request):
    db = get_database()
    conf = await su.load_config(db, None, None)
    return APIResponse(message="OK", data={
        "enabled": await su.subs_on(db, None, None),
        "plans": sp.public_plans(conf["plans"], conf["early"]),
        "early_bird": su.early_bird_block(conf),
        "trial_days": conf["trial_days"],
    })


CODE_CHECK_PER_MINUTE = 10
_code_hits: Dict[str, Deque[float]] = defaultdict(deque)


def _too_many(ip: str) -> bool:
    now = time.monotonic()
    hits = _code_hits[ip]
    while hits and now - hits[0] > 60:
        hits.popleft()
    if len(hits) >= CODE_CHECK_PER_MINUTE:
        return True
    hits.append(now)
    if len(_code_hits) > 10000:  # keep memory bounded
        for k in [k for k, v in _code_hits.items() if not v][:5000]:
            _code_hits.pop(k, None)
    return False


@public_router.post("/code-check", response_model=APIResponse[Dict[str, Any]])
async def code_check(request: Request, body: CodeBody):
    """{valid: true, plan_id, price (code price), sell (normal price of that plan)} or {valid: false, reason: invalid|off|too_many}.
    10 checks per minute per IP (an 11th answers too_many). Prices are this app's `sub_plans`."""
    if _too_many(su.client_ip(request) or "?"):
        return APIResponse(message="OK", data={"valid": False, "reason": "too_many"})
    code = _norm_code(body.code)
    if not _code_ok(code):
        return APIResponse(message="OK", data={"valid": False, "reason": "invalid"})
    conf = await su.load_config(get_database(), None, None)
    check = await su.partners_check_code(code, conf["plans"], su.client_ip(request))
    if not check.get("valid"):
        return APIResponse(message="OK", data={"valid": False, "reason": check.get("reason") or "invalid"})
    plan = sp.plan_by_id(conf["plans"], check["plan_id"])
    return APIResponse(message="OK", data={"valid": True, "plan_id": plan["id"], "price": plan["code"], "sell": sp.sell_price(plan, conf["early"])})


# ---- Portal API (partners service only) ---------------------------------------------------------------------------
def _portal_ok(key: Optional[str]) -> bool:
    return bool(settings.portal_api_key) and bool(key) and hmac.compare_digest(settings.portal_api_key, key)


@portal_router.post("/register-pro")
async def register_pro(body: RegisterPro, x_portal_key: Optional[str] = Header(None)):
    """A Premium partner's prepaid seat. New phone: the account is created like a normal sign-up (verified, active) and
    gets the plan's days. Phone already registered: 409 already_registered {pro, pro_until} unless confirm_existing is true,
    then that account's Pro is extended. Idempotent by seat_id (a retried seat returns the same result)."""
    if not _portal_ok(x_portal_key):
        return JSONResponse(status_code=401, content={"code": "unauthorized"})
    from app.routes.auth import new_user_doc
    db = get_database()
    conf = await su.load_config(db, None, None)
    plan = sp.plan_by_id(conf["plans"], body.plan_id)
    seat_txn = body.seat_id  # txn_id = seat id: one seat makes one grant

    done = await db.subscriptions.find_one({"txn_id": seat_txn}, {"_id": 0})
    if done and done.get("status") == "active":
        user = await db.users.find_one({"id": done["user_id"]}, {"_id": 0}) or {}
        if user.get("whatsapp_number") != body.phone:
            return JSONResponse(status_code=409, content={"code": "seat_used"})
        return {"existing": bool(done.get("existing")), "pro_until": su.iso(user.get("pro_until"))}

    user = await db.users.find_one({"whatsapp_number": body.phone}, {"_id": 0})
    existing = bool(user and user.get("is_verified"))
    if existing and not body.confirm_existing:
        return JSONResponse(status_code=409, content={"code": "already_registered", "pro": su.is_pro(user), "pro_until": su.iso(user.get("pro_until"))})
    now = datetime.utcnow()
    if not user:
        user = new_user_doc(body.phone, now)
        user.update({"full_name": body.name, "is_active": True, "is_verified": True})
        await db.users.insert_one(dict(user))
    elif not existing:
        # an unfinished sign-up (OTP asked, never completed): finish it the way complete-registration does
        await db.users.update_one({"id": user["id"]}, {"$set": {"full_name": body.name, "is_active": True, "is_verified": True,
                                                                 "otp_code": None, "otp_expiry": None, "otp_attempts": 0, "updated_at": now}})
    try:
        res = await su.grant(db, user["id"], body.plan_id, plan["days"], "seat", txn_id=seat_txn, amount=0)
    except su.GrantError as e:
        return JSONResponse(status_code=409, content={"code": "seat_used" if e.code == "already_used" else e.code})
    await db.subscriptions.update_one({"txn_id": seat_txn}, {"$set": {"existing": existing, "seat_id": body.seat_id}})
    return {"existing": existing, "pro_until": su.iso(res["pro_until"])}


class RefundBody(BaseModel):
    txn_id: str = Field(..., min_length=3, max_length=200)
    by: str = Field(..., min_length=1, max_length=100)
    reason: str = Field("admin refund", max_length=200)


@internal_router.post("/refund")
async def refund(body: RefundBody, x_portal_key: Optional[str] = Header(None)):
    """Admin dashboard refund of one Play/website Pro order (admin-backend calls this on localhost with the Portal key)."""
    if not _portal_ok(x_portal_key):
        return JSONResponse(status_code=401, content={"code": "unauthorized"})
    try:
        return await su.refund_order(get_database(), body.txn_id, body.by, body.reason)
    except su.RefundError as e:
        status = {"not_found": 404, "already_refunded": 409, "apple": 400, "not_refundable": 400}.get(e.code, 502)
        return JSONResponse(status_code=status, content={"code": e.code, "message": e.message})


@internal_router.post("/sync-voided")
async def sync_voided(x_portal_key: Optional[str] = Header(None)):
    """Google refunds/voids end the Pro of that purchase (same key as the Portal API). Cron: scripts/sync_google_voided.py."""
    if not _portal_ok(x_portal_key):
        return JSONResponse(status_code=401, content={"code": "unauthorized"})
    try:
        return await su.sync_google_voided(get_database())
    except pu.PurchaseError as e:
        return JSONResponse(status_code=503, content={"code": e.code, "message": e.message})
