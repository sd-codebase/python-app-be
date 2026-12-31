"""Partner sign-up and sign-in: phone + WhatsApp OTP, then a JWT bound to a session row."""
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta
from typing import Optional
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from pydantic import BaseModel, EmailStr, Field
from pymongo.errors import DuplicateKeyError

from app.partners import db as pdb
from app.partners import limits
from app.partners.config import settings
from app.partners.errors import fail
from app.utils.whatsapp import send_whatsapp_otp

AUDIENCE = "partners-portal"
MAX_FAILURES = 5
LOCK_MINUTES = 15
OTP_MINUTES = 10
RESEND_SECONDS = 60
PHONE = r"^[6-9]\d{9}$"

router = APIRouter(prefix="/auth", tags=["partners-auth"])
bearer = HTTPBearer(auto_error=False)


def ip_of(request: Request) -> Optional[str]:
    return request.client.host if request and request.client else None


async def audit(action: str, partner_id=None, request: Request = None, **detail) -> None:
    await pdb.database().partner_audit.insert_one(
        {"at": datetime.utcnow(), "action": action, "partner_id": partner_id, "ip": ip_of(request), "detail": detail})


def _otp_hash(phone: str, otp: str) -> str:
    return hmac.new(settings.partners_jwt_secret.encode(), f"{phone}:{otp}".encode(), hashlib.sha256).hexdigest()


class RegisterBody(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    phone: str = Field(..., pattern=PHONE)
    email: EmailStr


class PhoneBody(BaseModel):
    phone: str = Field(..., pattern=PHONE)


class OtpBody(BaseModel):
    phone: str = Field(..., pattern=PHONE)
    otp: str = Field(..., pattern=r"^\d{6}$")


def public_partner(p: dict) -> dict:
    return {k: p.get(k) for k in ("id", "name", "phone", "email", "type", "premium_status", "status", "created_at")}


async def _send(phone: str, request: Request, pending: Optional[dict]) -> dict:
    db = pdb.database()
    now = datetime.utcnow()
    row = await db.otp.find_one({"phone": phone})
    if row and row.get("locked_until") and row["locked_until"] > now:
        raise fail(429, "locked", "Too many wrong attempts. Try again in 15 minutes.")
    if row and row.get("sent_at") and now - row["sent_at"] < timedelta(seconds=RESEND_SECONDS):
        raise fail(429, "wait", "An OTP was just sent. Wait a minute before asking again.")
    if not limits.otp_per_phone.allow(phone) or not limits.otp_per_ip.allow(ip_of(request) or "-"):
        raise fail(429, "too_many", "Too many OTP requests. Try again later.")
    otp = f"{secrets.randbelow(1_000_000):06d}"
    await db.otp.update_one({"phone": phone}, {"$set": {
        "phone": phone, "otp_hash": _otp_hash(phone, otp), "expiry": now + timedelta(minutes=OTP_MINUTES),
        "sent_at": now, "tries": 0, "pending": pending}}, upsert=True)
    if not await send_whatsapp_otp(f"91{phone}", otp):
        await db.otp.update_one({"phone": phone}, {"$unset": {"sent_at": "", "otp_hash": ""}})
        raise fail(502, "whatsapp_failed", "WhatsApp did not accept the message. Try again.")
    return {"sent": True, "message": "OTP sent on WhatsApp"}


@router.post("/register")
async def register(data: RegisterBody, request: Request):
    """Step 1 of sign-up. The partner row is made only when the OTP is right (verify-otp)."""
    if await pdb.database().partners.find_one({"phone": data.phone}, {"_id": 1}):
        raise fail(409, "phone_registered", "This number is already registered. Log in instead.")
    out = await _send(data.phone, request, {"name": data.name.strip(), "email": str(data.email).lower()})
    await audit("register_otp_sent", None, request, phone=data.phone)
    return out


@router.post("/send-otp")
async def send_otp(data: PhoneBody, request: Request):
    """Log in, step 1."""
    partner = await pdb.database().partners.find_one({"phone": data.phone})
    if not partner:
        raise fail(404, "not_registered", "This number is not registered. Sign up first.")
    if partner.get("status") == "off":
        raise fail(403, "partner_off", "This account is switched off. Contact us.")
    out = await _send(data.phone, request, None)
    await audit("otp_sent", partner["id"], request)
    return out


async def _wrong(phone: str, row: dict) -> None:
    tries = row.get("tries", 0) + 1
    update = {"tries": tries}
    if tries >= MAX_FAILURES:
        update = {"tries": 0, "locked_until": datetime.utcnow() + timedelta(minutes=LOCK_MINUTES)}
        update["otp_hash"] = None
    await pdb.database().otp.update_one({"phone": phone}, {"$set": update})


@router.post("/verify-otp")
async def verify_otp(data: OtpBody, request: Request):
    """Step 2 of both sign-up and log-in. Returns {access_token, expires_at, partner}."""
    if not settings.partners_jwt_secret:
        raise fail(503, "not_set_up", "Sign-in is not set up")
    db = pdb.database()
    invalid = fail(401, "wrong_otp", "Wrong or expired OTP")
    now = datetime.utcnow()
    row = await db.otp.find_one({"phone": data.phone})
    if row and row.get("locked_until") and row["locked_until"] > now:
        raise fail(429, "locked", "Too many wrong attempts. Try again in 15 minutes.")
    if not row or not row.get("otp_hash"):
        raise invalid
    if row["expiry"] < now:
        raise invalid
    if not hmac.compare_digest(row["otp_hash"], _otp_hash(data.phone, data.otp)):
        await _wrong(data.phone, row)
        await audit("signin_failed", None, request, phone=data.phone)
        raise invalid
    # One use only: removed in the same step that accepts it
    used = await db.otp.update_one({"phone": data.phone, "otp_hash": row["otp_hash"]},
                                   {"$set": {"otp_hash": None, "tries": 0, "locked_until": None}})
    if not used.modified_count:
        raise invalid

    partner = await db.partners.find_one({"phone": data.phone})
    if not partner:
        pending = row.get("pending")
        if not pending:
            raise fail(404, "not_registered", "This number is not registered. Sign up first.")
        partner = {"id": str(uuid4()), "name": pending["name"], "phone": data.phone, "email": pending["email"],
                   "type": "partner", "premium_status": "none", "status": "on", "created_at": now}
        try:
            await db.partners.insert_one(dict(partner))
        except DuplicateKeyError:
            partner = await db.partners.find_one({"phone": data.phone})
        else:
            await audit("registered", partner["id"], request)
    if partner.get("status") == "off":
        raise fail(403, "partner_off", "This account is switched off. Contact us.")

    expires = now + timedelta(days=settings.partners_session_days)
    sid = str(uuid4())
    await db.partner_sessions.insert_one(
        {"id": sid, "partner_id": partner["id"], "created_at": now, "expires_at": expires, "revoked": False})
    token = jwt.encode({"sub": partner["id"], "sid": sid, "aud": AUDIENCE, "exp": expires},
                       settings.partners_jwt_secret, algorithm="HS256")
    await audit("signin", partner["id"], request)
    return {"access_token": token, "expires_at": expires.isoformat() + "Z", "partner": public_partner(partner)}


async def require_partner(credentials: HTTPAuthorizationCredentials = Depends(bearer)) -> dict:
    """The signed-in partner (dict from the partners collection, plus `_sid`)."""
    denied = fail(401, "signin_required", "Please log in again")
    if not credentials or not settings.partners_jwt_secret:
        raise denied
    try:
        payload = jwt.decode(credentials.credentials, settings.partners_jwt_secret, algorithms=["HS256"],
                             audience=AUDIENCE, options={"require_aud": True, "require_exp": True})
    except JWTError:
        raise denied
    db = pdb.database()
    session = await db.partner_sessions.find_one({"id": payload.get("sid"), "revoked": False})
    if not session or session["expires_at"] <= datetime.utcnow():
        raise denied
    partner = await db.partners.find_one({"id": session["partner_id"]})
    if not partner:
        raise denied
    if partner.get("status") == "off":
        raise fail(403, "partner_off", "This account is switched off. Contact us.")
    partner["_sid"] = session["id"]
    return partner


@router.post("/logout")
async def logout(request: Request, partner: dict = Depends(require_partner)):
    await pdb.database().partner_sessions.update_one({"id": partner["_sid"]}, {"$set": {"revoked": True}})
    await audit("signout", partner["id"], request)
    return {"ok": True}
