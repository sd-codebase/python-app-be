"""Admin dashboard: payments and credits for one app (`/apps/{app}/payments`).

Reads use the read-only user; the few writes (credit adjustment, packs setting) use the edit user and are written to the admin audit.
  GET  /summary                 totals by provider (30 days and all time) and the wallet totals
  GET  /purchases               every verified payment, newest first
  GET  /events                  every step of every payment (including refusals), newest first
  GET  /users/{id}/wallet       one student: balance, ledger, purchases, payment steps
  POST /users/{id}/adjust       add or take credits with a required reason (ledger row records the admin)
  GET/PUT /packs                the packs setting `credit_packs`
  GET  /pro-summary             Pro sales and refunds by source (30 days, all time), last hourly refund check, switches
  GET  /pro-orders              every Pro order (subscriptions), newest first, with its status and how a refund was found
  POST /pro-orders/refund       refund one Play or website order (asks the app backend, which asks Google/Razorpay)
Everything is shown whether or not the payment switches are on.
"""
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.admin.auth import audit, require_admin_session
from app.admin.db import any_app_db, app_db, edit_db
from app.admin.safe import clean
from app.utils import credits as cr

router = APIRouter(prefix="/apps/{app}/payments", tags=["admin-payments"], dependencies=[Depends(require_admin_session)])

MS = 15000
PROBLEM_STAGES = ["refused", "error", "webhook_bad_signature", "webhook_ignored", "consume_failed", "sub_refused", "rtdn_rejected",
                  "void_unconfirmed", "hourly_check_failed", "refund_failed"]
# app key -> (local port, folder under APPS_DIR) of its student backend, for the refund call
APP_BACKENDS = {"jeemain": (8050, "python-app-be"), "neet": (8051, "neet-backend"), "jeeadvanced": (8052, "jeeadvanced-backend"),
                "mpsc": (8053, "mpscgs-backend"), "mhtcetengineering": (8054, "mhtcetpcm-backend"), "mhtcetmedical": (8055, "mhtcetpcb-backend"),
                "policebharti": (8056, "policebharti-backend"),
                # School apps: only the Pro orders, summary and refund below use them
                "std4": (8057, "scholarship4-backend"), "std7": (8058, "scholarship7-backend"), "std18": (8059, "school18-backend")}
APPS_DIR = os.environ.get("ADMIN_APPS_DIR", "/var/www/apps")
PAID_SOURCES = ["play", "apple", "web"]
PLATFORMS = ("ios", "android", "web")
DEFAULT_PACKS = [
    {"id": "p99", "price": 99, "credits": {"ios": 200, "android": 250, "web": 300}},
    {"id": "p299", "price": 299, "credits": {"ios": 600, "android": 800, "web": 1000}},
    {"id": "p499", "price": 499, "credits": {"ios": 1000, "android": 1500, "web": 2000}},
    {"id": "p999", "price": 999, "credits": {"ios": 2200, "android": 3300, "web": 4500}},
]


async def _names(db, ids) -> Dict[str, Dict[str, Any]]:
    ids = list({i for i in ids if i})
    return {u["id"]: u async for u in db.users.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "full_name": 1, "whatsapp_number": 1})}


async def _with_users(db, rows: List[dict]) -> List[dict]:
    users = await _names(db, [r.get("user_id") for r in rows])
    for r in rows:
        u = users.get(r.get("user_id"), {})
        r["user_name"], r["whatsapp_number"] = u.get("full_name"), u.get("whatsapp_number")
    return rows


@router.get("/summary")
async def summary(app: str):
    db = app_db(app)
    since = datetime.utcnow() - timedelta(days=30)

    async def by_provider(match: dict):
        rows = await db.purchases.aggregate([{"$match": match}, {"$group": {"_id": "$provider", "count": {"$sum": 1}, "rupees": {"$sum": "$price"}, "credits": {"$sum": "$credits"}}}], maxTimeMS=MS).to_list(20)
        return {r["_id"]: {"count": r["count"], "rupees": r["rupees"], "credits": r["credits"]} for r in rows}

    wallets = await db.credit_wallets.aggregate([{"$group": {"_id": None, "users": {"$sum": 1}, "balance": {"$sum": "$balance"}}}], maxTimeMS=MS).to_list(1)
    refused = await db.payment_events.count_documents({"stage": {"$in": PROBLEM_STAGES}, "at": {"$gte": since}})
    flags = {f["key"]: bool(f.get("enabled")) async for f in db.feature_flags.find({"key": {"$in": ["credits", "payments"]}}, {"_id": 0, "key": 1, "enabled": 1})}
    return {"data": {"last_30_days": await by_provider({"at": {"$gte": since}}), "all_time": await by_provider({}),
                     "wallets": {"users": (wallets[0]["users"] if wallets else 0), "balance": (wallets[0]["balance"] if wallets else 0)},
                     "problems_30_days": refused, "flags": {"credits": flags.get("credits", False), "payments": flags.get("payments", False)}}}


@router.get("/purchases")
async def purchases(app: str, provider: Optional[str] = Query(None, pattern="^(google|apple|phonepe|razorpay)$"), page: int = Query(1, ge=1, le=500),
                    size: int = Query(20, ge=1, le=50), show_phones: bool = False):
    db = app_db(app)
    q = {"provider": provider} if provider else {}
    total = await db.purchases.count_documents(q, maxTimeMS=MS)
    rows = await db.purchases.find(q, {"_id": 0}).sort("at", -1).skip((page - 1) * size).limit(size).max_time_ms(MS).to_list(size)
    return {"data": clean({"total": total, "items": await _with_users(db, rows)}, show_phones)}


@router.get("/events")
async def events(app: str, stage: Optional[str] = Query(None, max_length=40), provider: Optional[str] = Query(None, pattern="^(google|apple|phonepe|razorpay)$"),
                 user_id: Optional[str] = Query(None, max_length=60), page: int = Query(1, ge=1, le=500), size: int = Query(20, ge=1, le=50), show_phones: bool = False):
    db = app_db(app)
    q: Dict[str, Any] = {k: v for k, v in (("stage", stage), ("provider", provider), ("user_id", user_id)) if v}
    total = await db.payment_events.count_documents(q, maxTimeMS=MS)
    rows = await db.payment_events.find(q, {"_id": 0}).sort("at", -1).skip((page - 1) * size).limit(size).max_time_ms(MS).to_list(size)
    return {"data": clean({"total": total, "items": await _with_users(db, rows)}, show_phones)}


@router.get("/users/{user_id}/wallet")
async def wallet(app: str, user_id: str, show_phones: bool = False):
    db = app_db(app)
    if not await db.users.find_one({"id": user_id}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="User not found")
    mine = {"user_id": user_id}
    ledger = await db.credit_ledger.find(mine, {"_id": 0}).sort("at", -1).limit(300).max_time_ms(MS).to_list(300)
    admins = {a for a in (r.get("by") for r in ledger) if a}
    if admins:  # show who made an admin change, by name
        from app.admin.db import panel
        names = {a["id"]: a.get("name") or a.get("whatsapp_number") async for a in panel().admins.find({"id": {"$in": list(admins)}}, {"_id": 0, "id": 1, "name": 1, "whatsapp_number": 1})}
        for r in ledger:
            if r.get("by"):
                r["by_name"] = names.get(str(r["by"]), str(r["by"]))
    return {"data": clean({
        "balance": await cr.get_balance(db, user_id), "ledger": ledger,
        "purchases": await db.purchases.find(mine, {"_id": 0}).sort("at", -1).limit(100).to_list(100),
        "events": await db.payment_events.find(mine, {"_id": 0}).sort("at", -1).limit(200).to_list(200),
    }, show_phones)}


class Adjust(BaseModel):
    amount: int = Field(..., description="Positive adds credits, negative takes them away")
    reason: str = Field(..., min_length=3, max_length=200)


@router.post("/users/{user_id}/adjust")
async def adjust(app: str, user_id: str, data: Adjust, request: Request, session: dict = Depends(require_admin_session)):
    if data.amount == 0:
        raise HTTPException(status_code=400, detail="Amount cannot be 0")
    if not await app_db(app).users.find_one({"id": user_id}, {"_id": 1}):
        raise HTTPException(status_code=404, detail="User not found")
    db = edit_db(app)
    cap_doc = await db.feature_flags.find_one({"key": "credit_admin_max_adjust"}, {"_id": 0, "value": 1})
    cap = (cap_doc or {}).get("value")
    cap = cap if isinstance(cap, int) and not isinstance(cap, bool) else 5000
    if abs(data.amount) > cap:
        raise HTTPException(status_code=400, detail=f"Largest allowed adjustment is {cap}")
    free_doc = await db.feature_flags.find_one({"key": "credit_free_grant"}, {"_id": 0, "value": 1})
    free = (free_doc or {}).get("value")
    free = free if isinstance(free, int) and not isinstance(free, bool) else cr.DEFAULT_FREE_GRANT
    by = str(session["admin_id"])
    try:
        if data.amount > 0:
            balance = await cr.grant(db, user_id, data.amount, "admin_credit", {}, None, data.reason, by, free_grant=free)
        else:
            balance = await cr.spend(db, user_id, -data.amount, "admin_debit", {}, None, data.reason, by, free_grant=free)
    except cr.InsufficientCredits as e:
        raise HTTPException(status_code=400, detail=f"The balance is only {e.balance}")
    await audit("credits_adjusted", session["admin_id"], request, app=app, user_id=user_id, amount=data.amount, reason=data.reason)
    return {"data": {"balance": balance}}


def _valid_packs(packs: Any) -> List[dict]:
    if not isinstance(packs, list) or not 1 <= len(packs) <= 12:
        raise HTTPException(status_code=400, detail="Give between 1 and 12 packs")
    out, seen = [], set()
    for p in packs:
        ok = isinstance(p, dict) and isinstance(p.get("id"), str) and 1 <= len(p["id"]) <= 40 and isinstance(p.get("credits"), dict)
        whole = lambda v: isinstance(v, int) and not isinstance(v, bool) and v >= 0  # noqa: E731
        if not ok or p["id"] in seen or not whole(p.get("price")) or p["price"] < 1 or not all(whole(p["credits"].get(k)) and p["credits"][k] > 0 for k in PLATFORMS):
            raise HTTPException(status_code=400, detail="Each pack needs a unique id, a price, and credits above 0 for ios, android and web")
        seen.add(p["id"])
        out.append({"id": p["id"], "price": p["price"], "credits": {k: p["credits"][k] for k in PLATFORMS}})
    return out


@router.get("/packs")
async def packs(app: str):
    doc = await app_db(app).feature_flags.find_one({"key": "credit_packs"}, {"_id": 0, "value": 1})
    try:
        value = _valid_packs((doc or {}).get("value")) if doc else None
    except HTTPException:
        value = None
    return {"data": {"packs": value or DEFAULT_PACKS, "is_default": value is None}}


class PacksBody(BaseModel):
    packs: List[dict]


@router.put("/packs")
async def save_packs(app: str, body: PacksBody, request: Request, session: dict = Depends(require_admin_session)):
    packs_ = _valid_packs(body.packs)
    await edit_db(app).feature_flags.update_one(
        {"key": "credit_packs"}, {"$set": {"key": "credit_packs", "type": "json", "value": packs_, "updated_at": datetime.utcnow()}, "$setOnInsert": {"enabled": True}}, upsert=True)
    await audit("credit_packs_saved", session["admin_id"], request, app=app, packs=packs_)
    return {"data": {"packs": packs_}}


class FlagBody(BaseModel):
    key: str = Field(..., pattern="^(credits|payments)$")
    enabled: bool


@router.put("/flags")
async def set_flag(app: str, body: FlagBody, request: Request, session: dict = Depends(require_admin_session)):
    """Switch the `credits` or `payments` feature on or off for this app (everyone; per-user or per-version targeting stays in App settings)."""
    await edit_db(app).feature_flags.update_one({"key": body.key}, {"$set": {"enabled": body.enabled, "updated_at": datetime.utcnow()}, "$setOnInsert": {"key": body.key}}, upsert=True)
    await audit("payment_flag_changed", session["admin_id"], request, app=app, key=body.key, enabled=body.enabled)
    return {"data": {"key": body.key, "enabled": body.enabled}}


GATEWAYS = ("phonepe", "razorpay")


@router.get("/gateways")
async def gateways(app: str):
    """Which web payment gateways are switched on (setting `web_gateways`). Both are on when nothing is saved."""
    doc = await app_db(app).feature_flags.find_one({"key": "web_gateways"}, {"_id": 0, "value": 1})
    value = (doc or {}).get("value")
    return {"data": {g: (bool(value.get(g, True)) if isinstance(value, dict) else True) for g in GATEWAYS}}


class GatewaysBody(BaseModel):
    phonepe: bool
    razorpay: bool


@router.put("/gateways")
async def save_gateways(app: str, body: GatewaysBody, request: Request, session: dict = Depends(require_admin_session)):
    """Switch each web gateway on or off. With both on the student picks; with one on the app uses it; with none on, web buying is unavailable."""
    value = {"phonepe": body.phonepe, "razorpay": body.razorpay}
    await edit_db(app).feature_flags.update_one(
        {"key": "web_gateways"}, {"$set": {"key": "web_gateways", "type": "json", "value": value, "updated_at": datetime.utcnow()}, "$setOnInsert": {"enabled": True}}, upsert=True)
    await audit("web_gateways_saved", session["admin_id"], request, app=app, **value)
    return {"data": value}


# ---- Pro (subscriptions) ----------------------------------------------------------------------------------------------
async def _pro_totals(db, match: dict) -> Dict[str, Any]:
    rows = await db.subscriptions.aggregate([{"$match": {**match, "status": {"$in": ["active", "voided"]}}},
                                             {"$group": {"_id": {"source": "$source", "status": "$status"}, "count": {"$sum": 1}, "rupees": {"$sum": "$amount"}}}],
                                            maxTimeMS=MS).to_list(50)
    out: Dict[str, Any] = {}
    for r in rows:
        src, st = r["_id"].get("source") or "other", r["_id"].get("status")
        o = out.setdefault(src, {"count": 0, "rupees": 0, "refunded": 0, "refunded_rupees": 0})
        o["count"] += r["count"]
        o["rupees"] += r["rupees"] or 0
        if st == "voided":
            o["refunded"] += r["count"]
            o["refunded_rupees"] += r["rupees"] or 0
    return out


@router.get("/pro-summary")
async def pro_summary(app: str):
    db = any_app_db(app)
    since = datetime.utcnow() - timedelta(days=30)
    last = await db.payment_events.find_one({"stage": {"$in": ["hourly_check", "hourly_check_failed"]}}, {"_id": 0}, sort=[("at", -1)])
    last_notice = await db.payment_events.find_one({"stage": {"$regex": "^rtdn_|^void_"}}, {"_id": 0}, sort=[("at", -1)])
    flags = {f["key"]: bool(f.get("enabled")) async for f in db.feature_flags.find({"key": {"$in": ["payments", "subscriptions", "subscriptions_ios"]}},
                                                                                     {"_id": 0, "key": 1, "enabled": 1})}
    pro_now = await db.users.count_documents({"pro_until": {"$gt": datetime.utcnow()}}, maxTimeMS=MS)
    return {"data": clean({"last_30_days": await _pro_totals(db, {"created_at": {"$gte": since}}), "all_time": await _pro_totals(db, {}),
                           "pro_users_now": pro_now, "last_check": last, "last_notice": last_notice,
                           "refund_available": app in APP_BACKENDS,
                           "flags": {k: flags.get(k, False) for k in ("payments", "subscriptions", "subscriptions_ios")}})}


@router.get("/pro-orders")
async def pro_orders(app: str, source: Optional[str] = Query(None, pattern="^(play|apple|web|trial|admin|seat|code)$"),
                     status: Optional[str] = Query(None, pattern="^(active|voided|cancelled|pending)$"),
                     paid_only: bool = False, page: int = Query(1, ge=1, le=500), size: int = Query(20, ge=1, le=50), show_phones: bool = False):
    db = any_app_db(app)
    q: Dict[str, Any] = {}
    if source:
        q["source"] = source
    elif paid_only:
        q["source"] = {"$in": PAID_SOURCES}
    if status:
        q["status"] = status
    total = await db.subscriptions.count_documents(q, maxTimeMS=MS)
    rows = await db.subscriptions.find(q, {"_id": 0}).sort("created_at", -1).skip((page - 1) * size).limit(size).max_time_ms(MS).to_list(size)
    return {"data": clean({"total": total, "items": await _with_users(db, rows)}, show_phones)}


class RefundBody(BaseModel):
    txn_id: str = Field(..., min_length=3, max_length=200)
    reason: str = Field(..., min_length=3, max_length=200)


def _portal_key(folder: str) -> str:
    from dotenv import dotenv_values
    try:
        return dotenv_values(os.path.join(APPS_DIR, folder, ".env")).get("PORTAL_API_KEY") or ""
    except Exception:
        return ""


@router.post("/pro-orders/refund")
async def refund_order(app: str, body: RefundBody, request: Request, session: dict = Depends(require_admin_session)):
    """The money goes back through Google Play or Razorpay and Pro from that order ends at once. App Store: not possible (Apple only)."""
    import httpx
    if app not in APP_BACKENDS:
        raise HTTPException(status_code=404, detail="Unknown app")
    port, folder = APP_BACKENDS[app]
    key = _portal_key(folder)
    if not key:
        raise HTTPException(status_code=503, detail="Refunds work only on the server's admin (the app's key is not on this computer).")
    row = await any_app_db(app).subscriptions.find_one({"txn_id": body.txn_id}, {"_id": 0, "user_id": 1, "amount": 1, "source": 1})
    if not row:
        raise HTTPException(status_code=404, detail="Order not found")
    by = f"admin:{session['admin_id']}"
    try:
        async with httpx.AsyncClient(timeout=40) as c:
            r = await c.post(f"http://127.0.0.1:{port}/api/internal/subscriptions/refund", headers={"X-Portal-Key": key},
                             json={"txn_id": body.txn_id, "by": by, "reason": body.reason})
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail="The app server did not answer. Nothing was refunded.")
    d = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
    await audit("pro_refund" if r.status_code == 200 else "pro_refund_failed", session["admin_id"], request, app=app, txn_id=body.txn_id,
                user_id=row.get("user_id"), amount=row.get("amount"), source=row.get("source"), reason=body.reason, result=d.get("code") or r.status_code)
    if r.status_code != 200:
        raise HTTPException(status_code=400 if r.status_code < 500 else 502, detail=d.get("message") or "The refund did not go through.")
    return {"data": d, "message": "Refunded. Pro from this order has ended."}
