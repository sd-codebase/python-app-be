"""Partner API for the portal site (JWT of a signed-in partner)."""
from datetime import datetime, timedelta
from typing import Optional

import httpx
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.partners import db as pdb
from app.partners.auth import PHONE, audit, public_partner, require_partner
from app.partners.config import settings
from app.partners.errors import fail
from app.partners.manage import partner_totals
from app.partners.prices import APPS, CODE_PERIODS
from app.partners.rules import code_candidates, normalize_code, normalize_seat_id, random_suffixes, valid_code

MAX_CODES = 20
PENDING_SECONDS = 120  # a seat stuck in "pending" (crash mid-call) is free again after this

router = APIRouter(tags=["partners"])


def _clean(row: dict, drop=()) -> dict:
    return {k: v for k, v in row.items() if k != "_id" and k not in drop}


@router.get("/me")
async def me(partner: dict = Depends(require_partner)):
    db = pdb.database()
    seats = {"unused": 0, "used": 0}
    if partner.get("type") == "premium":
        for s in ("unused", "used"):
            seats[s] = await db.seats.count_documents({"partner_id": partner["id"], "status": s})
    return {"partner": public_partner(partner), "totals": await partner_totals(db, partner["id"]),
            "codes": await db.partner_codes.count_documents({"partner_id": partner["id"]}), "seats": seats}


# ---- codes ----

class CodeBody(BaseModel):
    code: str = Field(..., min_length=4, max_length=16)
    period: str = Field(..., pattern=r"^(m6|y1)$")


@router.get("/codes")
async def list_codes(partner: dict = Depends(require_partner)):
    db = pdb.database()
    stats = {}
    async for s in db.partner_sales.find({"partner_id": partner["id"]}, {"code": 1, "earn": 1}):
        c = stats.setdefault(s["code"], {"sales": 0, "earned": 0})
        c["sales"] += 1
        c["earned"] += int(s.get("earn") or 0)
    codes = []
    async for c in db.partner_codes.find({"partner_id": partner["id"]}).sort("created_at", -1):
        codes.append({"code": c["code"], "period": c["period"], "status": c["status"],
                      "created_at": c.get("created_at"), **stats.get(c["code"], {"sales": 0, "earned": 0})})
    return {"codes": codes}


@router.get("/codes/suggest")
async def suggest_codes(base: Optional[str] = Query(None, max_length=60), partner: dict = Depends(require_partner)):
    """Up to 5 free code names built from `base` (default: the partner's name)."""
    db = pdb.database()
    stem = base or partner.get("name") or ""
    out = []
    for c in code_candidates(stem) + random_suffixes(stem, 10):
        if len(out) == 5:
            break
        if c not in out and valid_code(c) and not await db.partner_codes.find_one({"code": c}, {"_id": 1}):
            out.append(c)
    return {"suggestions": out}


@router.post("/codes")
async def create_code(data: CodeBody, request: Request, partner: dict = Depends(require_partner)):
    db = pdb.database()
    code = normalize_code(data.code)
    if not valid_code(code):
        raise fail(400, "bad_code", "Use 4 to 16 letters A-Z and digits 0-9 only")
    if data.period not in CODE_PERIODS:
        raise fail(400, "bad_period", "Period must be m6 or y1")
    if await db.partner_codes.count_documents({"partner_id": partner["id"]}) >= MAX_CODES:
        raise fail(400, "too_many_codes", f"You can have up to {MAX_CODES} codes")
    row = {"code": code, "partner_id": partner["id"], "period": data.period, "status": "on",
           "admin_off": False, "created_at": datetime.utcnow()}
    try:
        await db.partner_codes.insert_one(dict(row))
    except DuplicateKeyError:
        raise fail(409, "code_taken", "This code is already taken. Try another name.")
    await audit("code_created", partner["id"], request, code=code, period=data.period)
    return {"code": _clean(row, ("admin_off", "partner_id"))}


@router.post("/codes/{code}/toggle")
async def toggle_code(code: str, request: Request, partner: dict = Depends(require_partner)):
    db = pdb.database()
    row = await db.partner_codes.find_one({"code": normalize_code(code), "partner_id": partner["id"]})
    if not row:
        raise fail(404, "code_not_found", "No such code")
    new = "off" if row["status"] == "on" else "on"
    if new == "on" and row.get("admin_off"):
        raise fail(403, "code_off_by_admin", "This code was switched off by us. Contact us.")
    await db.partner_codes.update_one({"code": row["code"]}, {"$set": {"status": new}})
    await audit("code_toggled", partner["id"], request, code=row["code"], status=new)
    return {"code": row["code"], "status": new}


# ---- sales ----

@router.get("/sales")
async def list_sales(limit: int = Query(100, ge=1, le=500), skip: int = Query(0, ge=0),
                     partner: dict = Depends(require_partner)):
    db = pdb.database()
    rows = []
    cur = db.partner_sales.find({"partner_id": partner["id"]}).sort("created_at", -1).skip(skip).limit(limit)
    async for r in cur:
        rows.append({k: r.get(k) for k in ("payment_id", "app_for", "plan_id", "code", "price", "earn",
                                           "settled", "settled_at", "created_at")})
    return {"totals": await partner_totals(db, partner["id"]), "sales": rows}


# ---- Premium ----

@router.post("/premium/request")
async def request_premium(request: Request, partner: dict = Depends(require_partner)):
    if partner.get("type") == "premium":
        return {"premium_status": "approved"}
    await pdb.database().partners.update_one(
        {"id": partner["id"]}, {"$set": {"premium_status": "requested", "premium_requested_at": datetime.utcnow()}})
    await audit("premium_requested", partner["id"], request)
    return {"premium_status": "requested"}


def require_premium(partner: dict = Depends(require_partner)) -> dict:
    if partner.get("type") != "premium":
        raise fail(403, "premium_required", "Only for Premium partners")
    return partner


@router.get("/seats")
async def list_seats(status: Optional[str] = Query(None, pattern=r"^(unused|used|cancelled)$"),
                     app_for: Optional[str] = None, partner: dict = Depends(require_premium)):
    db = pdb.database()
    summary = {}
    seats = []
    async for s in db.seats.find({"partner_id": partner["id"]}).sort("created_at", -1):
        st = "unused" if s["status"] == "pending" else s["status"]
        key = (s["app_for"], s["plan_id"])
        summary.setdefault(key, {"app_for": s["app_for"], "plan_id": s["plan_id"], "unused": 0, "used": 0, "cancelled": 0})
        summary[key][st] += 1
        if (status and st != status) or (app_for and s["app_for"] != app_for):
            continue
        seats.append({"id": s["id"], "app_for": s["app_for"], "plan_id": s["plan_id"], "status": st,
                      "student_name": s.get("student_name"), "student_phone": s.get("student_phone"),
                      "existing": s.get("existing"), "used_at": s.get("used_at"), "created_at": s.get("created_at")})
    return {"summary": list(summary.values()), "seats": seats}


class SeatRegisterBody(BaseModel):
    seat_id: str = Field(..., min_length=8, max_length=24)
    name: str = Field(..., min_length=2, max_length=80)
    phone: str = Field(..., pattern=PHONE)
    # The number already has an account: the partner saw the warning and agreed to extend that user's Pro
    confirm_existing: bool = False


async def register_pro_on_app(app_for: str, body: dict):
    """POST {backend}/api/portal/register-pro. Returns (status_code, json body or {})."""
    backend = settings.app_backends.get(app_for) or {}
    if not backend.get("url") or not backend.get("portal_key"):
        return 503, {"code": "backend_not_set_up"}
    async with httpx.AsyncClient(timeout=20) as client:
        r = await client.post(backend["url"].rstrip("/") + "/api/portal/register-pro", json=body,
                              headers={"X-Portal-Key": backend["portal_key"]})
    try:
        data = r.json()
    except ValueError:
        data = {}
    return r.status_code, data if isinstance(data, dict) else {}


def _body(data: dict) -> dict:
    """FastAPI wraps errors in {"detail": {...}}; accept both shapes."""
    return data.get("detail") if isinstance(data.get("detail"), dict) else data


def _is_already_registered(status: int, data: dict) -> bool:
    return status == 409 and _body(data).get("code", "already_registered") == "already_registered"


@router.post("/seats/register")
async def register_seat(data: SeatRegisterBody, request: Request, partner: dict = Depends(require_premium)):
    """Use one unused seat to make a NEW account Pro in the seat's course."""
    db = pdb.database()
    seat_id = normalize_seat_id(data.seat_id)
    now = datetime.utcnow()
    seat = await db.seats.find_one_and_update(
        {"id": seat_id, "partner_id": partner["id"],
         "$or": [{"status": "unused"}, {"status": "pending", "pending_at": {"$lt": now - timedelta(seconds=PENDING_SECONDS)}}]},
        {"$set": {"status": "pending", "pending_at": now}}, return_document=ReturnDocument.AFTER)
    if not seat:
        row = await db.seats.find_one({"id": seat_id, "partner_id": partner["id"]}, {"status": 1})
        if not row:
            raise fail(404, "seat_not_found", "No such seat")
        raise fail(409, "seat_not_unused", "This seat is already used or cancelled")

    async def back_to_unused():
        await db.seats.update_one({"id": seat_id, "status": "pending"}, {"$set": {"status": "unused"}, "$unset": {"pending_at": ""}})

    body = {"name": data.name.strip(), "phone": data.phone, "plan_id": seat["plan_id"], "seat_id": seat_id,
            "confirm_existing": data.confirm_existing}
    try:
        status, resp = await register_pro_on_app(seat["app_for"], body)
    except httpx.HTTPError:
        await back_to_unused()
        raise fail(502, "app_unreachable", "The course server did not answer. The seat is still unused. Try again.")
    if _is_already_registered(status, resp):
        await back_to_unused()
        await audit("seat_already_registered", partner["id"], request, seat_id=seat_id)
        info = _body(resp)
        raise fail(409, "already_registered", "This number is already registered",
                   pro=bool(info.get("pro")), pro_until=info.get("pro_until"))
    if not 200 <= status < 300:
        await back_to_unused()
        raise fail(502, "app_error", "The course server refused the request. The seat is still unused.")
    existing = bool(_body(resp).get("existing"))
    pro_until = _body(resp).get("pro_until")
    await db.seats.update_one({"id": seat_id}, {"$set": {
        "status": "used", "student_name": body["name"], "student_phone": data.phone, "used_at": datetime.utcnow(),
        "existing": existing, "pro_until": pro_until}, "$unset": {"pending_at": ""}})
    await audit("seat_used", partner["id"], request, seat_id=seat_id, app_for=seat["app_for"], existing=existing)
    return {"seat_id": seat_id, "status": "used", "app_for": seat["app_for"], "plan_id": seat["plan_id"],
            "student_name": body["name"], "student_phone": data.phone, "existing": existing, "pro_until": pro_until}


