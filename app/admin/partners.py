"""Admin dashboard: the partner program, edited directly in the partners portal database (setting
ADMIN_PARTNERS_DATABASE_NAME, default "partners", on the editing connection). Every change goes to the admin audit.

Partners and codes
  GET  /partners                         list/search; codes, sales, earned, not settled per partner
  GET  /partners/{id}                    one partner with codes and seat counts
  POST /partners/{id}/premium            {approve: true|false}  approve or remove Premium
  PUT  /partners/{id}/status             {status: on|off}
  GET  /partners/codes                   ?partner_id= &search=
  PUT  /partners/codes/{code}/status     {status: on|off}
Prepaid seats (Premium partners)
  GET  /partners/seat-batches            ?partner_id= &app=
  POST /partners/seat-batches            {partner_id, app, plan_id (m6|y1), count, amount, payment_ref} -> N random unique seat ids
  GET  /partners/seats                   ?batch_id= &partner_id= &app= &status= &search= &page= &size=
  POST /partners/seats/{id}/cancel       unused seats only
Sales (settled outside the system)
  GET  /partners/sales/totals            per partner: sales, earned, not settled
  GET  /partners/sales                   ?partner_id= &settled= &page= &size=
  POST /partners/sales/{payment_id}/settle
  POST /partners/{id}/sales/settle-all
"""
import re
import secrets
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field

from app.admin.auth import audit, require_admin_session
from app.admin.db import ALL_APPS, partners_db
from app.admin.safe import clean
from app.admin.subscriptions import PLAN_NAMES, may_write

router = APIRouter(prefix="/partners", tags=["admin-partners"], dependencies=[Depends(require_admin_session)])

# app_for -> admin app key, and the seat id prefix (NEET-7KQ4-M9XP)
APP_KEYS = {db_name: key for key, (_n, db_name, _r) in ALL_APPS.items()}
SEAT_PREFIX = {  # same as the partners service (app/partners/prices.py APPS)
    "jee-mains": "JEEM", "neet": "NEET", "jee-advanced": "JEEA", "mht-cet-pcm": "PCM", "mht-cet-pcb": "PCB",
    "mpsc-gs": "MPSC", "police-bharti": "POLICE", "scholarship-4": "STD4", "scholarship-7": "STD7", "school-1-8": "STD18",
}
SEAT_CHARS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # as the partners service: no 0/O, 1/I/L
MAX_SEATS = 500
LIMIT = 5000


def _app_for(app: str) -> str:
    if app in ALL_APPS:
        return ALL_APPS[app][1]
    if app in APP_KEYS:
        return app
    raise HTTPException(status_code=404, detail="Unknown app")


def _app_name(app_for: Optional[str]) -> str:
    key = APP_KEYS.get(app_for or "")
    return ALL_APPS[key][0] if key else (app_for or "-")


def new_seat_id(app_for: str) -> str:
    part = lambda: "".join(secrets.choice(SEAT_CHARS) for _ in range(4))  # noqa: E731
    return f"{SEAT_PREFIX.get(app_for, 'SEAT')}-{part()}-{part()}"


async def _partner(pid: str) -> dict:
    p = await partners_db().partners.find_one({"id": pid}, {"_id": 0})
    if not p:
        raise HTTPException(status_code=404, detail="Partner not found")
    return p


async def _names(ids) -> Dict[str, str]:
    ids = list({i for i in ids if i})
    return {p["id"]: p.get("name") or "-" async for p in partners_db().partners.find({"id": {"$in": ids}}, {"_id": 0, "id": 1, "name": 1})}


def _by(session: dict) -> str:
    return str(session["admin_id"])


# ---------- partners and codes ----------

@router.get("")
async def list_partners(search: str = Query("", max_length=60), type: Optional[str] = Query(None, pattern="^(partner|premium)$"),
                        premium_status: Optional[str] = Query(None, pattern="^(none|requested|approved)$"),
                        status: Optional[str] = Query(None, pattern="^(on|off)$"), show_phones: bool = False):
    db = partners_db()
    q: Dict[str, Any] = {k: v for k, v in (("type", type), ("premium_status", premium_status), ("status", status)) if v}
    if search.strip():
        text = {"$regex": re.escape(search.strip()), "$options": "i"}
        q["$or"] = [{"name": text}, {"phone": text}, {"email": text}, {"id": search.strip()}]
    partners = await db.partners.find(q, {"_id": 0}).sort("created_at", -1).limit(500).to_list(500)
    ids = [p["id"] for p in partners]
    codes = await db.partner_codes.find({"partner_id": {"$in": ids}}, {"_id": 0, "partner_id": 1}).to_list(LIMIT)
    sales = await db.partner_sales.find({"partner_id": {"$in": ids}}, {"_id": 0, "partner_id": 1, "earn": 1, "settled": 1}).to_list(LIMIT * 4)
    for p in partners:
        mine = [s for s in sales if s.get("partner_id") == p["id"]]
        p["codes"] = sum(1 for c in codes if c.get("partner_id") == p["id"])
        p["sales"] = len(mine)
        p["earned"] = sum(int(s.get("earn") or 0) for s in mine)
        p["not_settled"] = sum(int(s.get("earn") or 0) for s in mine if not s.get("settled"))
    requests = await db.partners.count_documents({"premium_status": "requested"})
    return {"data": clean({"items": partners, "premium_requests": requests}, show_phones)}


@router.get("/codes")
async def list_codes(partner_id: Optional[str] = Query(None, max_length=60), search: str = Query("", max_length=20)):
    q: Dict[str, Any] = {}
    if partner_id:
        q["partner_id"] = partner_id
    if search.strip():
        q["code"] = {"$regex": "^" + re.escape(search.strip().upper())}
    rows = await partners_db().partner_codes.find(q, {"_id": 0}).sort("code", 1).limit(1000).to_list(1000)
    names = await _names(r.get("partner_id") for r in rows)
    for r in rows:
        r["partner_name"] = names.get(r.get("partner_id"), "-")
    return {"data": clean(rows)}


class CodeStatus(BaseModel):
    status: str = Field(..., pattern="^(on|off)$")


@router.put("/codes/{code}/status")
async def set_code_status(code: str, body: CodeStatus, request: Request, session: dict = Depends(require_admin_session)):
    db = partners_db()
    code = code.strip().upper()
    old = await db.partner_codes.find_one({"code": code}, {"_id": 0})
    if not old:
        raise HTTPException(status_code=404, detail="Code not found")
    async with may_write("the partners database"):
        await db.partner_codes.update_one({"code": code}, {"$set": {"status": body.status, "admin_off": body.status == "off",
                                                                     "updated_at": datetime.utcnow(), "updated_by": _by(session)}})
    await audit("partner_code_status", session["admin_id"], request, code=code, partner_id=old.get("partner_id"), old=old.get("status"), new=body.status)
    return {"data": clean({**old, "status": body.status}), "message": f"Code {code} {body.status.upper()}"}


# ---------- seats ----------

@router.get("/seat-batches")
async def list_batches(partner_id: Optional[str] = Query(None, max_length=60), app: Optional[str] = Query(None, max_length=30)):
    q: Dict[str, Any] = {}
    if partner_id:
        q["partner_id"] = partner_id
    if app:
        q["app_for"] = _app_for(app)
    db = partners_db()
    rows = await db.seat_batches.find(q, {"_id": 0}).sort("created_at", -1).limit(500).to_list(500)
    names = await _names(r.get("partner_id") for r in rows)
    seats = await db.seats.find({"batch_id": {"$in": [r["id"] for r in rows]}}, {"_id": 0, "batch_id": 1, "status": 1}).to_list(LIMIT * 4)
    for r in rows:
        r["partner_name"] = names.get(r.get("partner_id"), "-")
        r["app_name"] = _app_name(r.get("app_for"))
        mine = [s for s in seats if s.get("batch_id") == r["id"]]
        r["counts"] = {st: sum(1 for s in mine if s.get("status") == st) for st in ("unused", "used", "cancelled")}
    return {"data": clean(rows)}


class NewBatch(BaseModel):
    partner_id: str = Field(..., min_length=1, max_length=60)
    app: str = Field(..., min_length=1, max_length=30)
    plan_id: str = Field(..., pattern="^(m6|y1)$")
    count: int = Field(..., ge=1, le=MAX_SEATS)
    amount: int = Field(..., ge=0, le=10**8)
    payment_ref: str = Field(..., min_length=2, max_length=120)


@router.post("/seat-batches")
async def create_batch(body: NewBatch, request: Request, session: dict = Depends(require_admin_session)):
    app_for = _app_for(body.app)
    partner = await _partner(body.partner_id)
    if partner.get("type") != "premium":
        raise HTTPException(status_code=400, detail="Seats are only for Premium partners. Approve Premium first.")
    db = partners_db()
    try:  # best effort: the partners service also makes this index
        await db.seats.create_index("id", unique=True)
    except Exception:
        pass
    ids: List[str] = []
    for _ in range(20):  # a clash is very unlikely (32^8 ids); retry the few that clash
        want = {new_seat_id(app_for) for _ in range(body.count - len(ids))} - set(ids)
        taken = {s["id"] async for s in db.seats.find({"id": {"$in": list(want)}}, {"_id": 0, "id": 1})}
        ids += sorted(want - taken)
        if len(ids) >= body.count:
            break
    if len(ids) < body.count:
        raise HTTPException(status_code=500, detail="Could not make unique seat ids, try again")
    now = datetime.utcnow()
    batch = {"id": str(uuid.uuid4()), "partner_id": body.partner_id, "app_for": app_for, "plan_id": body.plan_id, "count": body.count,
             "amount": body.amount, "payment_ref": body.payment_ref.strip(), "created_at": now, "created_by": _by(session)}
    seats = [{"id": sid, "batch_id": batch["id"], "partner_id": body.partner_id, "app_for": app_for, "plan_id": body.plan_id,
              "status": "unused", "student_name": None, "student_phone": None, "used_at": None, "created_at": now} for sid in ids]
    async with may_write("the partners database"):
        await db.seat_batches.insert_one(dict(batch))
        await db.seats.insert_many([dict(s) for s in seats], ordered=False)
    await audit("seat_batch_created", session["admin_id"], request, batch_id=batch["id"], partner_id=body.partner_id, app_for=app_for,
                plan_id=body.plan_id, count=body.count, amount=body.amount, payment_ref=batch["payment_ref"])
    return {"data": clean({**batch, "seat_ids": ids, "partner_name": partner.get("name"), "app_name": _app_name(app_for)}),
            "message": f"{body.count} {PLAN_NAMES[body.plan_id]} seats for {_app_name(app_for)} added to {partner.get('name')}"}


@router.get("/seats")
async def list_seats(batch_id: Optional[str] = Query(None, max_length=60), partner_id: Optional[str] = Query(None, max_length=60),
                     app: Optional[str] = Query(None, max_length=30), status: Optional[str] = Query(None, pattern="^(unused|pending|used|cancelled)$"),
                     search: str = Query("", max_length=40), page: int = Query(1, ge=1, le=1000), size: int = Query(50, ge=1, le=200),
                     show_phones: bool = False):
    q: Dict[str, Any] = {k: v for k, v in (("batch_id", batch_id), ("partner_id", partner_id), ("status", status)) if v}
    if app:
        q["app_for"] = _app_for(app)
    if search.strip():
        text = {"$regex": re.escape(search.strip()), "$options": "i"}
        q["$or"] = [{"id": text}, {"student_name": text}, {"student_phone": text}]
    db = partners_db()
    total = await db.seats.count_documents(q)
    rows = await db.seats.find(q, {"_id": 0}).sort([("created_at", -1), ("id", 1)]).skip((page - 1) * size).limit(size).to_list(size)
    names = await _names(r.get("partner_id") for r in rows)
    for r in rows:
        r["partner_name"] = names.get(r.get("partner_id"), "-")
        r["app_name"] = _app_name(r.get("app_for"))
    return {"data": clean({"total": total, "items": rows}, show_phones)}


@router.post("/seats/{seat_id}/cancel")
async def cancel_seat(seat_id: str, request: Request, session: dict = Depends(require_admin_session)):
    seat_id = seat_id.strip().upper()
    db = partners_db()
    seat = await db.seats.find_one({"id": seat_id}, {"_id": 0})
    if not seat:
        raise HTTPException(status_code=404, detail="Seat not found")
    async with may_write("the partners database"):
        done = await db.seats.update_one({"id": seat_id, "status": "unused"},
                                         {"$set": {"status": "cancelled", "cancelled_at": datetime.utcnow(), "cancelled_by": _by(session)}})
    if not done.modified_count:
        raise HTTPException(status_code=409, detail=f"Only unused seats can be cancelled; this one is {seat.get('status')}")
    await audit("seat_cancelled", session["admin_id"], request, seat_id=seat_id, partner_id=seat.get("partner_id"), batch_id=seat.get("batch_id"))
    return {"data": clean({**seat, "status": "cancelled"}), "message": f"Seat {seat_id} cancelled"}


# ---------- sales ----------

@router.get("/sales/totals")
async def sales_totals():
    db = partners_db()
    sales = await db.partner_sales.find({}, {"_id": 0, "partner_id": 1, "earn": 1, "price": 1, "settled": 1}).to_list(LIMIT * 20)
    totals: Dict[str, dict] = {}
    for s in sales:
        t = totals.setdefault(s.get("partner_id") or "-", {"partner_id": s.get("partner_id"), "sales": 0, "paid": 0, "earned": 0, "not_settled": 0})
        earn = int(s.get("earn") or 0)
        t["sales"] += 1
        t["paid"] += int(s.get("price") or 0)
        t["earned"] += earn
        t["not_settled"] += 0 if s.get("settled") else earn
    names = await _names(totals)
    rows = sorted(totals.values(), key=lambda t: (-t["not_settled"], -t["earned"]))
    for r in rows:
        r["partner_name"] = names.get(r["partner_id"], "-")
    return {"data": rows}


@router.get("/sales")
async def list_sales(partner_id: Optional[str] = Query(None, max_length=60), settled: Optional[bool] = None,
                     page: int = Query(1, ge=1, le=1000), size: int = Query(50, ge=1, le=200)):
    q: Dict[str, Any] = {}
    if partner_id:
        q["partner_id"] = partner_id
    if settled is not None:
        q["settled"] = True if settled else {"$ne": True}
    db = partners_db()
    total = await db.partner_sales.count_documents(q)
    rows = await db.partner_sales.find(q, {"_id": 0}).sort("created_at", -1).skip((page - 1) * size).limit(size).to_list(size)
    names = await _names(r.get("partner_id") for r in rows)
    for r in rows:
        r["partner_name"] = names.get(r.get("partner_id"), "-")
        r["app_name"] = _app_name(r.get("app_for"))
    return {"data": clean({"total": total, "items": rows})}


@router.post("/sales/{payment_id}/settle")
async def settle_one(payment_id: str, request: Request, session: dict = Depends(require_admin_session)):
    db = partners_db()
    sale = await db.partner_sales.find_one({"payment_id": payment_id}, {"_id": 0})
    if not sale:
        raise HTTPException(status_code=404, detail="Sale not found")
    if sale.get("settled"):
        raise HTTPException(status_code=409, detail="Already settled")
    now = datetime.utcnow()
    async with may_write("the partners database"):
        await db.partner_sales.update_one({"payment_id": payment_id, "settled": {"$ne": True}}, {"$set": {"settled": True, "settled_at": now, "settled_by": _by(session)}})
    await audit("partner_sale_settled", session["admin_id"], request, payment_id=payment_id, partner_id=sale.get("partner_id"), earn=sale.get("earn"))
    return {"data": clean({**sale, "settled": True, "settled_at": now}), "message": "Marked settled"}


# ---------- one partner (after the fixed paths above) ----------

@router.get("/{partner_id}")
async def one_partner(partner_id: str, show_phones: bool = False):
    p = await _partner(partner_id)
    db = partners_db()
    p["codes_list"] = await db.partner_codes.find({"partner_id": partner_id}, {"_id": 0}).sort("code", 1).to_list(500)
    seats = await db.seats.find({"partner_id": partner_id}, {"_id": 0, "status": 1}).to_list(LIMIT * 4)
    p["seats"] = {st: sum(1 for s in seats if s.get("status") == st) for st in ("unused", "used", "cancelled")}
    return {"data": clean(p, show_phones)}


class Premium(BaseModel):
    approve: bool


@router.post("/{partner_id}/premium")
async def set_premium(partner_id: str, body: Premium, request: Request, session: dict = Depends(require_admin_session)):
    old = await _partner(partner_id)
    change = {"type": "premium", "premium_status": "approved"} if body.approve else {"type": "partner", "premium_status": "none"}
    async with may_write("the partners database"):
        await partners_db().partners.update_one({"id": partner_id}, {"$set": {**change, "updated_at": datetime.utcnow(), "updated_by": _by(session)}})
    await audit("partner_premium", session["admin_id"], request, partner_id=partner_id, approve=body.approve,
                old={"type": old.get("type"), "premium_status": old.get("premium_status")}, new=change)
    return {"data": clean({**old, **change}), "message": f"{old.get('name')}: Premium {'approved' if body.approve else 'removed'}"}


class PartnerStatus(BaseModel):
    status: str = Field(..., pattern="^(on|off)$")


@router.put("/{partner_id}/status")
async def set_partner_status(partner_id: str, body: PartnerStatus, request: Request, session: dict = Depends(require_admin_session)):
    old = await _partner(partner_id)
    async with may_write("the partners database"):
        await partners_db().partners.update_one({"id": partner_id}, {"$set": {"status": body.status, "updated_at": datetime.utcnow(), "updated_by": _by(session)}})
        if body.status == "off":  # signed-in portal sessions end at once (as the partners service does)
            await partners_db().partner_sessions.update_many({"partner_id": partner_id}, {"$set": {"revoked": True}})
    await audit("partner_status", session["admin_id"], request, partner_id=partner_id, old=old.get("status"), new=body.status)
    return {"data": clean({**old, "status": body.status}), "message": f"{old.get('name')} switched {body.status.upper()}"}


@router.post("/{partner_id}/sales/settle-all")
async def settle_all(partner_id: str, request: Request, session: dict = Depends(require_admin_session)):
    p = await _partner(partner_id)
    db = partners_db()
    open_ = await db.partner_sales.find({"partner_id": partner_id, "settled": {"$ne": True}}, {"_id": 0, "payment_id": 1, "earn": 1}).to_list(LIMIT * 4)
    if not open_:
        raise HTTPException(status_code=409, detail="Nothing to settle")
    ids = [s["payment_id"] for s in open_]
    amount = sum(int(s.get("earn") or 0) for s in open_)
    async with may_write("the partners database"):
        await db.partner_sales.update_many({"payment_id": {"$in": ids}, "settled": {"$ne": True}},
                                           {"$set": {"settled": True, "settled_at": datetime.utcnow(), "settled_by": _by(session)}})
    await audit("partner_sales_settled_all", session["admin_id"], request, partner_id=partner_id, count=len(ids), earn=amount, payment_ids=ids[:200])
    return {"data": {"count": len(ids), "earned": amount}, "message": f"{len(ids)} sales of {p.get('name')} (₹{amount:,}) marked settled"}
