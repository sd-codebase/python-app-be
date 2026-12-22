"""Credit wallet and ledger (one wallet per user per app database).

collections:
  credit_wallets: {user_id (unique), balance, created_at, updated_at}
  credit_ledger:  {id, user_id, delta, balance_after, type, ref, reason, idem_key (unique, optional), by, at}
Every change goes through grant() or spend(); a balance never goes below zero (the update is conditional, so two
requests at once cannot both spend the same credits) and an idem_key makes a retried request change nothing twice.
Costs and amounts come from settings (see DEFAULT_COSTS); nothing here is hard-wired to a price.
"""
from datetime import datetime
from typing import Any, Dict, Optional
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

# type of test (set_test.test_type) -> price key
COST_KEY = {"topic": "chapter", "chapter": "chapter", "subject": "subject", "course": "mock", "mock": "mock", "pyq": "pyq"}
DEFAULT_COSTS = {
    "chapter": {"generate": 3, "review": 2},
    "subject": {"generate": 7, "review": 3},
    "mock": {"generate": 15, "review": 10},
    "pyq": {"generate": 15, "review": 10},
}
DEFAULT_FREE_GRANT = 500
DEFAULT_AD_REWARD = 5
DEFAULT_AD_DAILY_CAP = 20


class InsufficientCredits(Exception):
    def __init__(self, needed: int, balance: int):
        super().__init__("Not enough credits")
        self.needed, self.balance = needed, balance


_indexed = False


async def _ensure_indexes(db) -> None:
    global _indexed
    if _indexed:
        return
    await db.credit_wallets.create_index("user_id", unique=True)
    await db.credit_ledger.create_index("idem_key", unique=True, sparse=True)
    await db.credit_ledger.create_index([("user_id", 1), ("at", -1)])
    await db.credit_ledger.create_index([("ref.device", 1), ("type", 1), ("at", -1)], sparse=True)
    await db.ad_ssv.create_index("transaction_id", unique=True)
    await db.ad_ssv.create_index([("user_id", 1), ("custom_data", 1)])
    _indexed = True


def merge_costs(setting: Any) -> Dict[str, Dict[str, int]]:
    """DEFAULT_COSTS with any valid whole-number overrides from the `credit_costs` setting laid over them."""
    out = {k: dict(v) for k, v in DEFAULT_COSTS.items()}
    if isinstance(setting, dict):
        for kind, prices in setting.items():
            if kind in out and isinstance(prices, dict):
                for action in ("generate", "review"):
                    v = prices.get(action)
                    if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
                        out[kind][action] = v
    return out


async def _log(db, user_id: str, delta: int, balance_after: int, type_: str, ref: Optional[dict], reason: Optional[str], idem_key: Optional[str], by: Optional[str]) -> None:
    doc = {"id": str(uuid4()), "user_id": user_id, "delta": delta, "balance_after": balance_after, "type": type_,
           "ref": ref or {}, "reason": reason, "by": by, "at": datetime.utcnow()}
    if idem_key:
        doc["idem_key"] = idem_key
    await db.credit_ledger.insert_one(doc)


async def get_balance(db, user_id: str) -> Optional[int]:
    w = await db.credit_wallets.find_one({"user_id": user_id}, {"_id": 0, "balance": 1})
    return None if w is None else int(w["balance"])


async def ensure_wallet(db, user_id: str, free_grant: int) -> int:
    """Create the wallet with the free grant the first time; returns the balance."""
    await _ensure_indexes(db)
    existing = await get_balance(db, user_id)
    if existing is not None:
        return existing
    now = datetime.utcnow()
    try:
        await db.credit_wallets.insert_one({"user_id": user_id, "balance": max(free_grant, 0), "created_at": now, "updated_at": now})
    except DuplicateKeyError:
        return int(await get_balance(db, user_id) or 0)
    await _log(db, user_id, max(free_grant, 0), max(free_grant, 0), "free_grant", None, "Free credits", f"free:{user_id}", None)
    return max(free_grant, 0)


async def grant(db, user_id: str, amount: int, type_: str, ref: Optional[dict] = None, idem_key: Optional[str] = None,
                reason: Optional[str] = None, by: Optional[str] = None, free_grant: int = DEFAULT_FREE_GRANT) -> int:
    """Add credits (amount > 0). A repeated idem_key adds nothing and returns the current balance."""
    if amount <= 0:
        raise ValueError("amount must be positive")
    await ensure_wallet(db, user_id, free_grant)
    if idem_key and await db.credit_ledger.find_one({"idem_key": idem_key}, {"_id": 1}):
        return int(await get_balance(db, user_id) or 0)
    w = await db.credit_wallets.find_one_and_update(
        {"user_id": user_id}, {"$inc": {"balance": amount}, "$set": {"updated_at": datetime.utcnow()}}, return_document=ReturnDocument.AFTER)
    try:
        await _log(db, user_id, amount, int(w["balance"]), type_, ref, reason, idem_key, by)
    except DuplicateKeyError:  # a parallel identical request got in first: undo ours
        w = await db.credit_wallets.find_one_and_update({"user_id": user_id}, {"$inc": {"balance": -amount}}, return_document=ReturnDocument.AFTER)
    return int(w["balance"])


async def spend(db, user_id: str, amount: int, type_: str, ref: Optional[dict] = None, idem_key: Optional[str] = None,
                reason: Optional[str] = None, by: Optional[str] = None, free_grant: int = DEFAULT_FREE_GRANT) -> int:
    """Take credits. Raises InsufficientCredits when the balance is too low. A repeated idem_key charges nothing more."""
    balance = await ensure_wallet(db, user_id, free_grant)
    if idem_key and await db.credit_ledger.find_one({"idem_key": idem_key}, {"_id": 1}):
        return int(await get_balance(db, user_id) or 0)
    if amount <= 0:
        return balance
    w = await db.credit_wallets.find_one_and_update(
        {"user_id": user_id, "balance": {"$gte": amount}},
        {"$inc": {"balance": -amount}, "$set": {"updated_at": datetime.utcnow()}}, return_document=ReturnDocument.AFTER)
    if w is None:
        raise InsufficientCredits(amount, int(await get_balance(db, user_id) or 0))
    try:
        await _log(db, user_id, -amount, int(w["balance"]), type_, ref, reason, idem_key, by)
    except DuplicateKeyError:  # parallel identical request already charged: give ours back
        w = await db.credit_wallets.find_one_and_update({"user_id": user_id}, {"$inc": {"balance": amount}}, return_document=ReturnDocument.AFTER)
    return int(w["balance"])


async def refund(db, user_id: str, original_idem_key: str, reason: str = "Refund") -> Optional[int]:
    """Give back what a charge took (once). Returns the new balance, or None when there was nothing to refund."""
    charge = await db.credit_ledger.find_one({"idem_key": original_idem_key, "delta": {"$lt": 0}}, {"_id": 0})
    if not charge or charge.get("user_id") != user_id:
        return None
    return await grant(db, user_id, -int(charge["delta"]), "refund", {"for": original_idem_key}, f"refund:{original_idem_key}", reason)
