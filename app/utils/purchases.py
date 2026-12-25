"""Credit purchases: packs, the purchase record and the one idempotent way credits are granted for a payment.

collection purchases: {id, user_id, provider (google|apple|phonepe|razorpay), txn_id, product_id, pack_id, price, credits, status, at}
  unique on (provider, txn_id): the same payment can never be credited twice, whatever the app, the webhook or a retry does.
Packs, prices and bonuses are the admin setting `credit_packs` (json); DEFAULT_PACKS follows the plan (section K).
Users only ever see the credit number; the platform bonus is never shown.
"""
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import uuid4

from pymongo.errors import DuplicateKeyError

from app.utils import credits as cr

PLATFORMS = ("ios", "android", "web")
GATEWAYS = ("phonepe", "razorpay")  # web payment gateways; the admin setting `web_gateways` switches each on or off


def merge_gateways(setting) -> dict:
    """{phonepe: bool, razorpay: bool} from the setting; both on when the setting is missing or invalid."""
    if isinstance(setting, dict):
        return {g: bool(setting.get(g, True)) for g in GATEWAYS}
    return {g: True for g in GATEWAYS}
DEFAULT_PACKS: List[Dict[str, Any]] = [
    {"id": "p99", "price": 99, "credits": {"ios": 200, "android": 250, "web": 300}},
    {"id": "p299", "price": 299, "credits": {"ios": 600, "android": 800, "web": 1000}},
    {"id": "p499", "price": 499, "credits": {"ios": 1000, "android": 1500, "web": 2000}},
    {"id": "p999", "price": 999, "credits": {"ios": 2200, "android": 3300, "web": 4500}},
]
PROVIDER_PLATFORM = {"google": "android", "apple": "ios", "phonepe": "web", "razorpay": "web"}


async def log_event(db, stage: str, provider: str, user_id: Optional[str] = None, txn_id: Optional[str] = None, product_id: Optional[str] = None,
                    detail: Optional[str] = None) -> None:
    """Every small step of a payment is written down (collection payment_events), including refusals and why. Never raises: logging must not break a payment."""
    try:
        await db.payment_events.insert_one({"id": str(uuid4()), "at": datetime.utcnow(), "stage": stage, "provider": provider, "user_id": user_id,
                                            "txn_id": txn_id, "product_id": product_id, "detail": detail})
    except Exception:
        pass


class PurchaseError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _whole(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def merge_packs(setting: Any) -> List[Dict[str, Any]]:
    """The `credit_packs` setting when it is a valid list, otherwise the defaults. Bad entries are skipped."""
    if not isinstance(setting, list):
        return [dict(p) for p in DEFAULT_PACKS]
    out = []
    for p in setting:
        if isinstance(p, dict) and isinstance(p.get("id"), str) and _whole(p.get("price")) and isinstance(p.get("credits"), dict) \
                and all(_whole(p["credits"].get(k)) for k in PLATFORMS):
            out.append(p)
    return out or [dict(p) for p in DEFAULT_PACKS]


def pack_for_product(packs: List[dict], product_id: str, provider: str) -> Optional[dict]:
    """Store product ids are `<pack id>` by default (create `p99` etc. in the Play and App Store consoles) or `product_ids[platform]` when set."""
    platform = PROVIDER_PLATFORM[provider]
    for p in packs:
        if (p.get("product_ids") or {}).get(platform, p["id"]) == product_id:
            return p
    return None


async def _ensure_indexes(db) -> None:
    await db.purchases.create_index([("provider", 1), ("txn_id", 1)], unique=True)
    await db.purchases.create_index([("user_id", 1), ("at", -1)])
    await db.payment_events.create_index([("user_id", 1), ("at", -1)])
    await db.payment_events.create_index([("provider", 1), ("txn_id", 1)])


async def record_and_grant(db, user_id: str, provider: str, txn_id: str, pack: dict, free_grant: int = cr.DEFAULT_FREE_GRANT) -> Dict[str, Any]:
    """Record a verified payment and add its credits once. Returns {balance, credits, already}.
    A payment already credited to another user is refused (a purchase token cannot be replayed on a different account)."""
    await _ensure_indexes(db)
    amount = pack["credits"][PROVIDER_PLATFORM[provider]]
    doc = {"id": str(uuid4()), "user_id": user_id, "provider": provider, "txn_id": txn_id, "product_id": pack["id"], "pack_id": pack["id"],
           "price": pack["price"], "credits": amount, "status": "paid", "at": datetime.utcnow()}
    already = False
    try:
        await db.purchases.insert_one(doc)
    except DuplicateKeyError:
        prev = await db.purchases.find_one({"provider": provider, "txn_id": txn_id}, {"_id": 0, "user_id": 1})
        if not prev or prev["user_id"] != user_id:
            raise PurchaseError("already_used", "This purchase belongs to a different account.")
        already = True
    await log_event(db, "repeat_request" if already else "recorded", provider, user_id, txn_id, pack["id"], f"{amount} credits")
    # Granting is idempotent too (idem_key), so a crash between insert and grant is healed by simply retrying.
    balance = await cr.grant(db, user_id, amount, "purchase", {"provider": provider, "pack": pack["id"], "price": pack["price"]},
                             idem_key=f"purchase:{provider}:{txn_id}", reason="Credits added", free_grant=free_grant)
    await log_event(db, "granted", provider, user_id, txn_id, pack["id"], f"{amount} credits, balance {balance}")
    return {"balance": balance, "credits": amount, "already": already}
