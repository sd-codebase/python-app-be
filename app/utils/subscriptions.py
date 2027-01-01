"""Pro subscriptions: who is Pro, the one idempotent way Pro days are granted, and the partners-service client.

Everything is behind the flag `subscriptions` (default OFF). With the flag off nothing here changes what users see.

collection subscriptions: {id, user_id, plan_id (m1|m3|m6|y1|trial|seat|admin), days, source (play|web|seat|trial|admin),
  txn_id (unique, sparse), amount (rupees), code, partner_id, start, end, status (pending|active), created_at}
users: pro_until (naive UTC datetime), trial_used_at, offer_dismissed_at, sub_applied [subscription ids already added to
  pro_until; makes a retried grant add its days only once].
Pro = pro_until > now. Every grant extends from max(now, pro_until).
"""
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
from uuid import uuid4

import httpx
from fastapi import HTTPException, Request
from pymongo.errors import DuplicateKeyError

from app.config import settings
from app.utils import sub_plans as sp

FLAG = "subscriptions"
IOS_FLAG = "subscriptions_ios"  # iPhone gets Pro only when this is on too (Apple in-app purchase approved); default OFF
PARTNERS_TIMEOUT = 8.0


class GrantError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def target(request: Optional[Request]):
    """(app version, platform) from the app's headers, like app.routes.credits._target; the ?version=&platform= query
    (used by /auth/me and /features/me) when the headers are missing."""
    if request is None:
        return None, None
    q = request.query_params
    version = request.headers.get("x-app-version") or q.get("version")
    platform = (request.headers.get("x-app-platform") or q.get("platform") or "").lower() or None
    return version, platform


def account_id(user: dict) -> str:
    """Pro belongs to the signed-in account (Std 1-8: not to one of its users)."""
    return user.get("account_id") or user["id"]


async def subs_on(db, user: Optional[dict], request: Optional[Request] = None) -> bool:
    from app.routes.feature_flags import flag_on
    v, p = target(request)
    u = {"id": account_id(user)} if user and user.get("id") else None
    # Owner rule (2027-01-01): the Pro flow starts only when BOTH `payments` and `subscriptions` are on; until then
    # the current flow (watch an ad, then test/review) stays exactly as it is.
    # iPhone (2027-01-01): Pro there is sold only through Apple, so iPhone requests are never Pro-gated until `subscriptions_ios`
    # is on as well; otherwise an iPhone user could be refused a test with no way to buy.
    if (p or "") == "ios" and not await flag_on(db, IOS_FLAG, u, v, p):
        return False
    return await flag_on(db, "payments", u, v, p) and await flag_on(db, FLAG, u, v, p)


def apple_account_token(account: str) -> str:
    """The appAccountToken (a UUID) the iPhone app sets on a Pro purchase: the account id itself when it is a UUID
    (every account made by /auth is), else a stable UUID made from it."""
    from uuid import UUID, uuid5, NAMESPACE_URL
    try:
        return str(UUID(str(account)))
    except ValueError:
        return str(uuid5(NAMESPACE_URL, "entrancemocktest:" + str(account)))


def is_pro(user: Optional[dict], now: Optional[datetime] = None) -> bool:
    until = (user or {}).get("pro_until")
    return isinstance(until, datetime) and until > (now or datetime.utcnow())


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.replace(microsecond=0).isoformat() + "Z" if isinstance(dt, datetime) else None


async def require_pro(db, user: dict, request: Optional[Request]) -> None:
    """Gate for Pro-only actions. Does nothing while the flag is off for the user; otherwise a non-Pro user gets
    HTTP 403 {code: pro_required}."""
    if not await subs_on(db, user, request):
        return
    if is_pro(user):
        return
    raise HTTPException(status_code=403, detail={"code": "pro_required", "message": "This needs Pro."})


async def pro_fields(db, user: dict, request: Optional[Request]) -> Dict[str, Any]:
    """{pro, pro_until} for /auth/me and /features/me; empty while the flag is off (so those answers stay as they were)."""
    if not await subs_on(db, user, request):
        return {}
    return {"pro": is_pro(user), "pro_until": iso(user.get("pro_until"))}


async def load_config(db, user: Optional[dict], request: Optional[Request]) -> Dict[str, Any]:
    """Plans and trial/early-bird settings for this app (admin settings over the tier defaults)."""
    from app.routes.feature_flags import get_setting
    v, p = target(request)
    u = {"id": account_id(user)} if user and user.get("id") else None
    plans = sp.merge_plans(await get_setting(db, "sub_plans", None, u, v, p), settings.app_for)
    until = await get_setting(db, "sub_early_bird_until", sp.DEFAULT_EARLY_BIRD_UNTIL, u, v, p)
    early = sp.early_bird_active(until)
    days_early = await get_setting(db, "sub_trial_days_early", sp.DEFAULT_TRIAL_DAYS_EARLY, u, v, p)
    days_late = await get_setting(db, "sub_trial_days", sp.DEFAULT_TRIAL_DAYS, u, v, p)
    trial_days = days_early if early else days_late
    try:
        trial_days = max(0, int(trial_days))
    except (TypeError, ValueError):
        trial_days = sp.DEFAULT_TRIAL_DAYS_EARLY if early else sp.DEFAULT_TRIAL_DAYS
    return {"plans": plans, "early": early, "early_until": iso(sp.parse_until(until)) if early else None, "trial_days": trial_days}


def early_bird_block(conf: Dict[str, Any]) -> Dict[str, Any]:
    y1 = sp.plan_by_id(conf["plans"], "y1")
    return {"active": conf["early"], "until": conf["early_until"], "y1_price": sp.sell_price(y1, conf["early"]) if y1 else None}


_indexed_dbs: set = set()


async def ensure_indexes(db) -> None:
    key = id(db)
    if key in _indexed_dbs:
        return
    await db.subscriptions.create_index("txn_id", unique=True, sparse=True)
    await db.subscriptions.create_index([("user_id", 1), ("created_at", -1)])
    await db.sub_orders.create_index("merchant_order_id", unique=True)
    await db.sub_orders.create_index("razorpay_order_id", sparse=True)
    _indexed_dbs.add(key)


async def grant(db, user_id: str, plan_id: str, days: int, source: str, txn_id: Optional[str] = None, amount: int = 0,
                code: Optional[str] = None, partner_id: Optional[str] = None) -> Dict[str, Any]:
    """Add `days` of Pro once per txn_id. Returns {already, start, end, pro_until}.
    A txn_id already granted to another user raises GrantError(already_used). A crash half-way is healed by retrying:
    the record is written first (pending), the user's pro_until is moved once (guarded by sub_applied), then the record is
    marked active with its real start and end."""
    await ensure_indexes(db)
    now = datetime.utcnow()
    doc = {"id": str(uuid4()), "user_id": user_id, "plan_id": plan_id, "days": int(days), "source": source, "amount": int(amount or 0),
           "status": "pending", "created_at": now}
    if txn_id:
        doc["txn_id"] = txn_id
    if code:
        doc["code"] = code
    if partner_id:
        doc["partner_id"] = partner_id
    try:
        await db.subscriptions.insert_one(doc)
    except DuplicateKeyError:
        prev = await db.subscriptions.find_one({"txn_id": txn_id}, {"_id": 0})
        if not prev or prev["user_id"] != user_id:
            raise GrantError("already_used", "This purchase belongs to a different account.")
        if prev.get("status") == "voided":
            raise GrantError("voided", "This purchase was refunded or cancelled.")
        if prev.get("status") == "active":
            user = await db.users.find_one({"id": user_id}, {"_id": 0, "pro_until": 1}) or {}
            return {"already": True, "start": prev.get("start"), "end": prev.get("end"), "pro_until": user.get("pro_until"), "subscription": prev}
        doc = prev  # pending from an earlier, interrupted call: finish it

    start = end = None
    for _ in range(10):
        user = await db.users.find_one({"id": user_id}, {"_id": 0, "pro_until": 1, "sub_applied": 1})
        if user is None:
            raise GrantError("no_user", "User not found.")
        if doc["id"] in (user.get("sub_applied") or []):
            # days were added already; read back what they were
            end = user.get("pro_until")
            start = end - timedelta(days=doc["days"]) if end else now
            break
        current = user.get("pro_until")
        start = current if isinstance(current, datetime) and current > now else now
        end = start + timedelta(days=doc["days"])
        res = await db.users.update_one(
            {"id": user_id, "pro_until": current, "sub_applied": {"$ne": doc["id"]}},
            {"$set": {"pro_until": end, "updated_at": now}, "$push": {"sub_applied": doc["id"]}},
        )
        if res.modified_count == 1:
            break
    else:
        raise GrantError("busy", "Please try again.")
    await db.subscriptions.update_one({"id": doc["id"]}, {"$set": {"status": "active", "start": start, "end": end}})
    user = await db.users.find_one({"id": user_id}, {"_id": 0, "pro_until": 1}) or {}
    return {"already": False, "start": start, "end": end, "pro_until": user.get("pro_until"), "subscription": {**doc, "start": start, "end": end, "status": "active"}}


async def history(db, user_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    rows = db.subscriptions.find({"user_id": user_id, "status": "active"}, {"_id": 0}).sort("created_at", -1).limit(limit)
    return [{"plan_id": r["plan_id"], "source": r["source"], "start": iso(r.get("start")), "end": iso(r.get("end")), "amount": r.get("amount", 0)}
            async for r in rows]


async def current_source(db, user: dict) -> Optional[str]:
    """Source of the grant that runs last (the one whose end is pro_until), only while Pro."""
    if not is_pro(user):
        return None
    row = await db.subscriptions.find_one({"user_id": account_id(user), "status": "active", "end": user.get("pro_until")}, {"_id": 0, "source": 1})
    if row:
        return row["source"]
    rows = [r async for r in db.subscriptions.find({"user_id": account_id(user), "status": "active"}, {"_id": 0, "source": 1}).sort("created_at", -1).limit(1)]
    return rows[0]["source"] if rows else None


# ---- partners service (server-to-server) ------------------------------------------------------------------------
def client_ip(request: Optional[Request]) -> Optional[str]:
    """The student's IP as nginx passes it (X-Forwarded-For first hop, X-Real-IP), else the socket address."""
    if request is None:
        return None
    fwd = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    return fwd or request.headers.get("x-real-ip") or (request.client.host if request.client else None)


def _partners_headers() -> Dict[str, str]:
    return {"X-Internal-Key": settings.partners_internal_key}


def _unwrap(body: Any) -> Dict[str, Any]:
    """The partners service answers a plain object; {data: {..}, message} is accepted too."""
    if isinstance(body, dict) and isinstance(body.get("data"), dict):
        return body["data"]
    return body if isinstance(body, dict) else {}


async def partners_check_code(code: str, plans: Optional[List[Dict[str, Any]]] = None, client_ip: Optional[str] = None) -> Dict[str, Any]:
    """Ask the partners service about a code for THIS app. Returns {valid: true, plan_id, partner_id, ...} or
    {valid: false, reason}. No PARTNERS_API_URL set = every code is invalid. Errors and timeouts: reason `unavailable`."""
    if not settings.partners_api_url:
        return {"valid": False, "reason": "invalid"}
    url = settings.partners_api_url.rstrip("/") + "/api/internal/codes/check"
    try:
        async with httpx.AsyncClient(timeout=PARTNERS_TIMEOUT) as c:
            payload = {"code": code, "app_for": settings.app_for}
            if plans:
                payload["plans"] = plans  # this app's current sub_plans, so admin-edited prices apply there too
            if client_ip:
                payload["client_ip"] = client_ip
            r = await c.post(url, json=payload, headers=_partners_headers())
        if r.status_code == 429:
            return {"valid": False, "reason": "too_many"}
        if r.status_code in (400, 404):
            return {"valid": False, "reason": "invalid"}
        r.raise_for_status()
        d = _unwrap(r.json())
    except Exception:
        return {"valid": False, "reason": "unavailable"}
    if not d.get("valid"):
        return {"valid": False, "reason": d.get("reason") or "invalid"}
    if d.get("plan_id") not in sp.CODE_PLANS:
        return {"valid": False, "reason": "invalid"}
    return {"valid": True, "plan_id": d["plan_id"], "partner_id": d.get("partner_id"), "price": d.get("price"), "earn": d.get("earn")}


async def partners_report_sale(payment_id: str, plan_id: str, code: str, price: int, plans: Optional[List[Dict[str, Any]]] = None) -> bool:
    """Tell the partners service about a code sale. Idempotent there by payment_id. Returns True when it was accepted."""
    if not settings.partners_api_url:
        return False
    url = settings.partners_api_url.rstrip("/") + "/api/internal/sales"
    try:
        async with httpx.AsyncClient(timeout=PARTNERS_TIMEOUT) as c:
            payload = {"payment_id": payment_id, "app_for": settings.app_for, "plan_id": plan_id, "code": code, "price": price}
            if plans:
                payload["plans"] = plans
            r = await c.post(url, json=payload, headers=_partners_headers())
        return 200 <= r.status_code < 300 or r.status_code == 409
    except Exception:
        return False


# ---- Google refunds / voided purchases ----------------------------------------------------------------------------
VOIDED_WINDOW_MS = 30 * 24 * 3600 * 1000  # Google returns at most the last 30 days


async def void_apple(db, transaction_id: str, reason: str) -> Optional[str]:
    """End the Pro of one App Store purchase (Apple refunded or revoked it): mark the row voided and recompute that user's
    pro_until from the grants left. Returns the user id, or None when no active App Store row has this transaction."""
    row = await db.subscriptions.find_one({"source": "apple", "status": "active", "txn_id": str(transaction_id)}, {"_id": 0})
    if not row:
        return None
    await db.subscriptions.update_one({"id": row["id"]}, {"$set": {"status": "voided", "voided_at": datetime.utcnow(), "voided_reason": reason, "voided_source": "apple"}})
    await recompute_pro_until(db, row["user_id"])
    return row["user_id"]


def replay_pro_until(rows: List[Dict[str, Any]]) -> Optional[datetime]:
    """pro_until from the user's remaining grants, replayed in the order they were made: each one starts at
    max(its own time, the end so far), exactly like grant() did."""
    end: Optional[datetime] = None
    for r in sorted(rows, key=lambda x: x.get("created_at") or datetime.min):
        made = r.get("created_at") or r.get("start") or datetime.utcnow()
        base = end if end and end > made else made
        end = base + timedelta(days=int(r.get("days") or 0))
    return end


async def recompute_pro_until(db, user_id: str) -> Optional[datetime]:
    rows = [r async for r in db.subscriptions.find({"user_id": user_id, "status": "active"}, {"_id": 0})]
    end = replay_pro_until(rows)
    await db.users.update_one({"id": user_id}, {"$set": {"pro_until": end, "updated_at": datetime.utcnow()}})
    return end


async def _void_row(db, row: Dict[str, Any], when: Optional[datetime], reason: Any, source: Any, found_by: str) -> None:
    await db.subscriptions.update_one({"id": row["id"]}, {"$set": {
        "status": "voided", "voided_at": when or datetime.utcnow(), "voided_reason": reason, "voided_source": source, "voided_found_by": found_by}})


async def _active_play_row(db, order_id: Optional[str], token: Optional[str]) -> Optional[Dict[str, Any]]:
    q = {"source": "play", "status": "active"}
    row = await db.subscriptions.find_one({**q, "txn_id": order_id}, {"_id": 0}) if order_id else None
    if not row and token:
        row = await db.subscriptions.find_one({**q, "purchase_token": token}, {"_id": 0})
    return row


async def google_refund_confirmed(order_id: Optional[str], token: Optional[str], product_id: Optional[str], since_ms: int) -> bool:
    """Never trust a notice by itself: it counts only if Google's voided list (since since_ms) has this order/token, or Google's
    purchase record shows it cancelled."""
    from app.utils import store_verify as sv
    page = ""
    while True:
        res = await sv.google_voided(since_ms, page)
        for v in res["items"]:
            if (order_id and v.get("orderId") == order_id) or (token and v.get("purchaseToken") == token):
                return True
        page = res["next"]
        if not page:
            break
    if product_id and token:
        rec = await sv.google_purchase(product_id, token)
        return rec.get("purchaseState") == 1
    return False


async def handle_google_notice(db, note: Dict[str, Any], now_ms: Optional[int] = None) -> Dict[str, Any]:
    """One Play real-time developer notification (already authenticated). Logs every notice in payment_events (shown on the admin
    dashboard) and ends Pro only for a refund/void that Google confirms. Returns what happened, for the log and the response."""
    from app.config import settings
    from app.utils import purchases as pu
    now_ms = now_ms or int(datetime.utcnow().timestamp() * 1000)
    pkg = note.get("packageName")
    if settings.google_play_package and pkg != settings.google_play_package:
        await pu.log_event(db, "rtdn_other_app", "google", None, None, None, str(pkg)[:100])
        return {"ignored": "other app"}
    if note.get("testNotification") is not None:
        await pu.log_event(db, "rtdn_test", "google", None, None, None, "Play Console test notification")
        return {"test": True}
    otp = note.get("oneTimeProductNotification")
    if otp:
        kind = {1: "PURCHASED", 2: "CANCELED"}.get(otp.get("notificationType"), str(otp.get("notificationType")))
        row = await _active_play_row(db, None, otp.get("purchaseToken"))
        await pu.log_event(db, "rtdn_one_time", "google", row and row["user_id"], row and row.get("txn_id"), otp.get("sku"), kind)
        return {"one_time": kind}
    vp = note.get("voidedPurchaseNotification")
    if not vp:
        await pu.log_event(db, "rtdn_unknown", "google", None, None, None, ",".join(sorted(note.keys()))[:200])
        return {"ignored": "unknown type"}
    order_id, token = vp.get("orderId"), vp.get("purchaseToken")
    row = await _active_play_row(db, order_id, token)
    if not row:
        await pu.log_event(db, "void_no_match", "google", None, order_id, None, f"refundType={vp.get('refundType')}")
        return {"voided": False, "reason": "no active purchase"}
    event_ms = int(note.get("eventTimeMillis") or now_ms)
    since = max(event_ms - 3600_000, now_ms - VOIDED_WINDOW_MS + 60_000)
    if not await google_refund_confirmed(order_id, token, row.get("product_id"), since):
        await pu.log_event(db, "void_unconfirmed", "google", row["user_id"], row.get("txn_id"), row.get("product_id"), "hourly check will retry")
        return {"voided": False, "reason": "not confirmed by Google yet"}
    await _void_row(db, row, datetime.utcfromtimestamp(event_ms / 1000), f"refundType={vp.get('refundType')}", "rtdn", "instant_notice")
    await recompute_pro_until(db, row["user_id"])
    await pu.log_event(db, "sub_voided", "google", row["user_id"], row.get("txn_id"), row.get("product_id"), "instant notice")
    return {"voided": True}


async def scan_recent_play(db, days: int = 3) -> Dict[str, Any]:
    """Order-status scan: ask Google about every active Play purchase of the last `days` days; a cancelled/refunded one is voided."""
    from app.utils import purchases as pu
    from app.utils import store_verify as sv
    since = datetime.utcnow() - timedelta(days=days)
    checked, voided, users = 0, 0, set()
    async for row in db.subscriptions.find({"source": "play", "status": "active", "created_at": {"$gte": since},
                                            "purchase_token": {"$exists": True}, "product_id": {"$exists": True}}, {"_id": 0}):
        checked += 1
        rec = await sv.google_purchase(row["product_id"], row["purchase_token"])
        if rec.get("purchaseState") == 1:
            await _void_row(db, row, None, "purchaseState=1", "order_scan", "hourly_order_scan")
            await pu.log_event(db, "sub_voided", "google", row["user_id"], row.get("txn_id"), row.get("product_id"), "hourly check (order scan)")
            voided += 1
            users.add(row["user_id"])
    for uid in users:
        await recompute_pro_until(db, uid)
    return {"checked": checked, "voided": voided, "users": len(users)}


async def hourly_store_check(db) -> Dict[str, Any]:
    """Backup for missed notices (cron, hourly): Google's voided list + the order-status scan. Runs whether or not payments are
    switched on. Writes one payment_events line (stage hourly_check) with the counts, or hourly_check_failed."""
    from app.config import settings
    from app.utils import purchases as pu
    if not (settings.google_play_package and settings.google_play_service_account_json):
        return {"skipped": "Google Play not configured"}
    try:
        out = {"voided_list": await sync_google_voided(db), "order_scan": await scan_recent_play(db)}
    except Exception as e:
        await pu.log_event(db, "hourly_check_failed", "google", None, None, None, repr(e)[:300])
        raise
    n = out["voided_list"]["voided"] + out["order_scan"]["voided"]
    await pu.log_event(db, "hourly_check", "google", None, None, None,
                       f"voided {n} (list {out['voided_list']['checked']} checked, scan {out['order_scan']['checked']} checked)")
    return out


class RefundError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


async def refund_order(db, txn_id: str, by: str, reason: str) -> Dict[str, Any]:
    """Admin refund of one paid Pro order: Google Play (refund + revoke) or Razorpay (full refund). The store is asked first;
    only when it accepts is the row voided and the user's pro_until recomputed. App Store orders can't be refunded by us."""
    from app.utils import purchases as pu
    from app.utils import store_verify as sv
    row = await db.subscriptions.find_one({"txn_id": txn_id}, {"_id": 0})
    if not row:
        raise RefundError("not_found", "No such order.")
    if row.get("status") == "voided":
        raise RefundError("already_refunded", "This order is already refunded.")
    if row.get("source") == "apple":
        raise RefundError("apple", "App Store orders can only be refunded by the buyer with Apple (reportaproblem.apple.com).")
    if row.get("source") not in ("play", "web") or row.get("status") != "active":
        raise RefundError("not_refundable", "Only active Play Store or website orders can be refunded here.")
    provider = "google" if row["source"] == "play" else "razorpay"
    await pu.log_event(db, "refund_requested", provider, row["user_id"], txn_id, row.get("product_id"), f"by {by}: {reason}"[:300])
    try:
        if provider == "google":
            await sv.refund_google(txn_id)
            detail = "Google refund + revoke accepted"
        else:
            detail = "Razorpay refund " + str((await sv.refund_razorpay(txn_id, int(row.get("amount") or 0))).get("refund_id"))
    except Exception as e:
        msg = e.message if isinstance(e, pu.PurchaseError) else "Could not reach the store. Try again in a moment."
        await pu.log_event(db, "refund_failed", provider, row["user_id"], txn_id, row.get("product_id"), (getattr(e, "message", None) or repr(e))[:300])
        raise RefundError("refund_failed", msg)
    await db.subscriptions.update_one({"id": row["id"]}, {"$set": {"status": "voided", "voided_at": datetime.utcnow(), "voided_reason": reason[:200],
                                                                     "voided_source": "admin", "voided_found_by": "admin_refund", "refunded_by": by[:100]}})
    end = await recompute_pro_until(db, row["user_id"])
    await pu.log_event(db, "sub_voided", provider, row["user_id"], txn_id, row.get("product_id"), f"admin refund by {by}; {detail}"[:300])
    return {"refunded": True, "user_id": row["user_id"], "pro_until": iso(end) if end else None}


async def sync_google_voided(db, now_ms: Optional[int] = None) -> Dict[str, Any]:
    """Pull Google's voided purchases since the stored cursor (sub_meta {_id: "google_voided", last_ms}), mark the matching
    Play subscription rows voided (match by order id = txn_id, else by purchase_token) and recompute those users' pro_until
    from their remaining grants. Safe to run again. Returns {checked, voided, users, cursor_ms}."""
    from app.utils import purchases as pu
    from app.utils import store_verify as sv
    now_ms = now_ms or int(datetime.utcnow().timestamp() * 1000)
    meta = await db.sub_meta.find_one({"_id": "google_voided"}) or {}
    start = max(int(meta.get("last_ms") or 0), now_ms - VOIDED_WINDOW_MS + 60_000)
    checked, voided, users, newest, page = 0, 0, set(), start, ""
    while True:
        res = await sv.google_voided(start, page)
        for v in res["items"]:
            checked += 1
            vt = int(v.get("voidedTimeMillis") or 0)
            newest = max(newest, vt)
            row = await _active_play_row(db, v.get("orderId"), v.get("purchaseToken"))
            if not row:
                continue
            await _void_row(db, row, datetime.utcfromtimestamp(vt / 1000) if vt else None, v.get("voidedReason"), v.get("voidedSource"), "hourly_voided_list")
            await pu.log_event(db, "sub_voided", "google", row["user_id"], row.get("txn_id"), row.get("product_id"), "hourly check (voided list)")
            voided += 1
            users.add(row["user_id"])
        page = res["next"]
        if not page:
            break
    for uid in users:
        await recompute_pro_until(db, uid)
    await db.sub_meta.update_one({"_id": "google_voided"}, {"$set": {"last_ms": newest, "synced_at": datetime.utcnow()}}, upsert=True)
    return {"checked": checked, "voided": voided, "users": len(users), "cursor_ms": newest}
