"""Internal API, called server-to-server by the 10 app backends (header X-Internal-Key)."""
import hmac
from datetime import datetime
from typing import List, Optional

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from app.partners import db as pdb
from app.partners import limits
from app.partners.config import settings
from app.partners.errors import fail
from app.partners.prices import APPS, CODE_PERIODS, plan
from app.partners.rules import normalize_code, valid_code

router = APIRouter(prefix="/internal", tags=["partners-internal"])


def require_internal(x_internal_key: Optional[str] = Header(None)) -> None:
    if not settings.partners_internal_key:
        raise fail(503, "not_set_up", "Internal key is not set")
    if not x_internal_key or not hmac.compare_digest(x_internal_key, settings.partners_internal_key):
        raise fail(401, "bad_key", "Wrong internal key")


class CheckBody(BaseModel):
    code: str = Field(..., max_length=40)
    app_for: str
    client_ip: Optional[str] = Field(None, max_length=64)  # the student's IP, for the rate limit
    plans: Optional[List[dict]] = None  # the app's current (admin-edited) sub_plans; default = tier prices


def _no(reason: str) -> dict:
    return {"valid": False, "reason": reason}


@router.post("/codes/check", dependencies=[Depends(require_internal)])
async def check_code(data: CheckBody):
    if data.app_for not in APPS:
        raise fail(400, "unknown_app", "Unknown app_for")
    if not limits.code_check_all.allow("all") or (data.client_ip and not limits.code_check_per_ip.allow(data.client_ip)):
        return _no("too_many")
    code = normalize_code(data.code)
    if not valid_code(code):
        return _no("invalid")
    db = pdb.database()
    row = await db.partner_codes.find_one({"code": code})
    if not row:
        return _no("invalid")
    if row.get("status") != "on":
        return _no("off")
    partner = await db.partners.find_one({"id": row["partner_id"]}, {"status": 1})
    if not partner or partner.get("status") != "on":
        return _no("off")
    p = plan(data.app_for, row["period"], data.plans)
    if row["period"] not in CODE_PERIODS or not p or not p.get("code"):
        return _no("invalid")
    return {"valid": True, "code": code, "plan_id": row["period"], "days": p.get("days"), "show": p.get("show"),
            "price": int(p["code"]), "sell": int(p["sell"]), "earn": int(p.get("earn") or 0),
            "partner_id": row["partner_id"]}


class SaleBody(BaseModel):
    payment_id: str = Field(..., min_length=3, max_length=80)
    app_for: str
    plan_id: str
    code: str = Field(..., max_length=40)
    price: int = Field(..., ge=0)
    plans: Optional[List[dict]] = None


@router.post("/sales", dependencies=[Depends(require_internal)])
async def report_sale(data: SaleBody):
    """Record one Razorpay sale made with a code. Same payment_id twice = recorded once."""
    if data.app_for not in APPS:
        raise fail(400, "unknown_app", "Unknown app_for")
    db = pdb.database()
    old = await db.partner_sales.find_one({"payment_id": data.payment_id})
    if old:
        return {"recorded": True, "duplicate": True, "earn": old.get("earn", 0), "partner_id": old.get("partner_id")}
    code = normalize_code(data.code)
    row = await db.partner_codes.find_one({"code": code})
    if not row:
        raise fail(404, "code_not_found", "No such code")
    p = plan(data.app_for, data.plan_id, data.plans) or {}
    earn = int(p.get("earn") or 0) if data.plan_id == row["period"] else 0
    sale = {"payment_id": data.payment_id, "app_for": data.app_for, "plan_id": data.plan_id, "code": code,
            "price": data.price, "earn": earn, "partner_id": row["partner_id"], "settled": False,
            "settled_at": None, "created_at": datetime.utcnow()}
    try:
        await db.partner_sales.insert_one(sale)
    except DuplicateKeyError:
        old = await db.partner_sales.find_one({"payment_id": data.payment_id})
        return {"recorded": True, "duplicate": True, "earn": old.get("earn", 0), "partner_id": old.get("partner_id")}
    return {"recorded": True, "duplicate": False, "earn": earn, "partner_id": row["partner_id"]}
