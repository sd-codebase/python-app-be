"""Admin actions on the partners database. No web layer: the admin service imports these.

Every function takes the motor database of the partners DB as its first argument and raises
ManageError(code, message) when the action is not allowed.
"""
from datetime import datetime
from typing import Iterable, Optional
from uuid import uuid4

from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.partners.prices import APPS, CODE_PERIODS
from app.partners.rules import new_seat_id, normalize_code, normalize_seat_id

MAX_BATCH = 1000


class ManageError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


async def _audit(db, action: str, admin_id, **detail) -> None:
    await db.partner_audit.insert_one({"at": datetime.utcnow(), "action": action, "admin_id": admin_id, "detail": detail})


async def _partner(db, partner_id: str) -> dict:
    p = await db.partners.find_one({"id": partner_id})
    if not p:
        raise ManageError("partner_not_found", "No such partner")
    return p


async def create_seat_batch(db, partner_id: str, app_for: str, plan_id: str, count: int, amount: int = 0,
                            payment_ref: str = "", admin_id: Optional[str] = None) -> dict:
    """Add `count` unused seats (one course + plan) to a Premium partner. Returns the batch with its seat ids."""
    p = await _partner(db, partner_id)
    if p.get("type") != "premium":
        raise ManageError("not_premium", "Seats can be added only to a Premium partner")
    if app_for not in APPS:
        raise ManageError("unknown_app", "Unknown course")
    if plan_id not in CODE_PERIODS:
        raise ManageError("bad_plan", "Seats are for the 6-month (m6) or 1-year (y1) plan only")
    if not isinstance(count, int) or not 1 <= count <= MAX_BATCH:
        raise ManageError("bad_count", f"Count must be 1 to {MAX_BATCH}")
    now = datetime.utcnow()
    batch = {"id": str(uuid4()), "partner_id": partner_id, "app_for": app_for, "plan_id": plan_id, "count": count,
             "amount": int(amount or 0), "payment_ref": (payment_ref or "").strip(), "created_at": now,
             "created_by": admin_id}
    await db.seat_batches.insert_one(dict(batch))
    ids = []
    while len(ids) < count:
        seat = {"id": new_seat_id(app_for), "batch_id": batch["id"], "partner_id": partner_id, "app_for": app_for,
                "plan_id": plan_id, "status": "unused", "student_name": None, "student_phone": None,
                "used_at": None, "created_at": now}
        try:
            await db.seats.insert_one(seat)
        except DuplicateKeyError:
            continue  # random id already taken: draw again
        ids.append(seat["id"])
    await _audit(db, "seat_batch_created", admin_id, batch_id=batch["id"], partner_id=partner_id, count=count)
    batch["seat_ids"] = ids
    return batch


async def cancel_seat(db, seat_id: str, admin_id: Optional[str] = None) -> dict:
    """Cancel one unused seat. Used seats cannot be cancelled."""
    seat_id = normalize_seat_id(seat_id)
    seat = await db.seats.find_one_and_update(
        {"id": seat_id, "status": "unused"},
        {"$set": {"status": "cancelled", "cancelled_at": datetime.utcnow(), "cancelled_by": admin_id}},
        return_document=ReturnDocument.AFTER)
    if not seat:
        if await db.seats.find_one({"id": seat_id}, {"_id": 1}):
            raise ManageError("seat_not_unused", "Only an unused seat can be cancelled")
        raise ManageError("seat_not_found", "No such seat")
    await _audit(db, "seat_cancelled", admin_id, seat_id=seat_id)
    seat.pop("_id", None)
    return seat


async def mark_sales_settled(db, partner_id: str, payment_ids: Optional[Iterable[str]] = None,
                             admin_id: Optional[str] = None) -> dict:
    """Mark a partner's unsettled sales as settled: the given payment ids, or all of them. Returns counts."""
    await _partner(db, partner_id)
    q = {"partner_id": partner_id, "settled": False}
    if payment_ids is not None:
        q["payment_id"] = {"$in": list(payment_ids)}
    rows = [r async for r in db.partner_sales.find(q, {"payment_id": 1, "earn": 1})]
    if rows:
        await db.partner_sales.update_many({"payment_id": {"$in": [r["payment_id"] for r in rows]}, "settled": False},
                                           {"$set": {"settled": True, "settled_at": datetime.utcnow(), "settled_by": admin_id}})
    total = sum(int(r.get("earn") or 0) for r in rows)
    await _audit(db, "sales_settled", admin_id, partner_id=partner_id, count=len(rows), amount=total)
    return {"settled": len(rows), "amount": total}


async def set_premium(db, partner_id: str, on: bool, admin_id: Optional[str] = None) -> dict:
    """Approve (on) or remove (off) Premium."""
    await _partner(db, partner_id)
    update = {"type": "premium", "premium_status": "approved"} if on else {"type": "partner", "premium_status": "none"}
    await db.partners.update_one({"id": partner_id}, {"$set": update})
    await _audit(db, "premium_approved" if on else "premium_removed", admin_id, partner_id=partner_id)
    return await db.partners.find_one({"id": partner_id}, {"_id": 0})


async def set_partner_status(db, partner_id: str, on: bool, admin_id: Optional[str] = None) -> dict:
    await _partner(db, partner_id)
    await db.partners.update_one({"id": partner_id}, {"$set": {"status": "on" if on else "off"}})
    if not on:  # signed-in sessions end at once
        await db.partner_sessions.update_many({"partner_id": partner_id}, {"$set": {"revoked": True}})
    await _audit(db, "partner_on" if on else "partner_off", admin_id, partner_id=partner_id)
    return await db.partners.find_one({"id": partner_id}, {"_id": 0})


async def set_code_status(db, code: str, on: bool, admin_id: Optional[str] = None) -> dict:
    code = normalize_code(code)
    row = await db.partner_codes.find_one_and_update({"code": code}, {"$set": {"status": "on" if on else "off", "admin_off": not on}},
                                                     projection={"_id": 0}, return_document=ReturnDocument.AFTER)
    if not row:
        raise ManageError("code_not_found", "No such code")
    await _audit(db, "code_on" if on else "code_off", admin_id, code=code)
    return row


async def partner_totals(db, partner_id: str) -> dict:
    """Sales count and earnings of one partner: all, settled and not settled."""
    out = {"sales": 0, "earned": 0, "settled": 0, "unsettled": 0}
    async for r in db.partner_sales.find({"partner_id": partner_id}, {"earn": 1, "settled": 1}):
        e = int(r.get("earn") or 0)
        out["sales"] += 1
        out["earned"] += e
        out["settled" if r.get("settled") else "unsettled"] += e
    return out
