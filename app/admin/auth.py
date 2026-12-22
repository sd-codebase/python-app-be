"""Admin sign-in: WhatsApp number + password, then a WhatsApp OTP. No registration route exists."""
import hashlib
import hmac
import logging
import secrets
from datetime import datetime, timedelta
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from pydantic import BaseModel, Field

from app.admin.config import settings
from app.admin.db import panel
from app.utils.security import hash_password, verify_password
from app.utils.whatsapp import send_whatsapp_otp

AUDIENCE = "admin-panel"
MAX_FAILURES = 5
LOCK_MINUTES = 15
OTP_MINUTES = 10
RESEND_SECONDS = 60
IST = timedelta(hours=5, minutes=30)

router = APIRouter(prefix="/admin-auth", tags=["admin-auth"])
bearer = HTTPBearer()
# Compared against when the number is unknown, so both cases take the same time
_DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
log = logging.getLogger("admin")


def next_ist_midnight(now_utc: datetime) -> datetime:
    """The next 12 midnight in India, as a naive UTC time."""
    local = now_utc + IST
    return local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1) - IST


def _otp_hash(admin_id: str, otp: str) -> str:
    return hmac.new(settings.admin_jwt_secret.encode(), f"{admin_id}:{otp}".encode(), hashlib.sha256).hexdigest()


async def audit(action: str, admin_id=None, request: Request = None, **detail) -> None:
    await panel().admin_audit.insert_one({
        "at": datetime.utcnow(), "action": action, "admin_id": admin_id,
        "ip": request.client.host if request and request.client else None, "detail": detail,
    })


class PasswordStep(BaseModel):
    phone: str = Field(..., pattern=r"^[6-9]\d{9}$")
    password: str = Field(..., min_length=1, max_length=200)


class OtpStep(BaseModel):
    phone: str = Field(..., pattern=r"^[6-9]\d{9}$")
    otp: str = Field(..., pattern=r"^\d{6}$")


async def _failed(admin: dict) -> None:
    failures = admin.get("failed_attempts", 0) + 1
    update = {"failed_attempts": failures}
    if failures >= MAX_FAILURES:
        update = {"failed_attempts": 0, "locked_until": datetime.utcnow() + timedelta(minutes=LOCK_MINUTES)}
    await panel().admins.update_one({"id": admin["id"]}, {"$set": update})


def _locked(admin: dict) -> bool:
    return bool(admin.get("locked_until")) and admin["locked_until"] > datetime.utcnow()


@router.post("/send-otp")
async def send_otp(data: PasswordStep, request: Request):
    invalid = HTTPException(status_code=401, detail="Wrong number or password")
    admin = await panel().admins.find_one({"whatsapp_number": data.phone, "is_active": True})
    ok = verify_password(data.password, admin["password_hash"] if admin else _DUMMY_HASH)
    if admin and _locked(admin):
        raise HTTPException(status_code=429, detail="Too many wrong attempts. Try again in 15 minutes.")
    if not admin or not ok:
        if admin:
            await _failed(admin)
        await audit("signin_failed", admin and admin["id"], request, step="password")
        raise invalid
    now = datetime.utcnow()
    sent = admin.get("otp_sent_at")
    if sent and now - sent < timedelta(seconds=RESEND_SECONDS):
        raise HTTPException(status_code=429, detail="An OTP was just sent. Wait a minute before asking again.")
    otp = f"{secrets.randbelow(1_000_000):06d}"
    await panel().admins.update_one({"id": admin["id"]}, {"$set": {
        "otp_hash": _otp_hash(admin["id"], otp), "otp_expiry": now + timedelta(minutes=OTP_MINUTES),
        "otp_sent_at": now, "otp_tries": 0,
    }})
    if not await send_whatsapp_otp(f"91{data.phone}", otp):
        await panel().admins.update_one({"id": admin["id"]}, {"$unset": {"otp_sent_at": ""}})
        raise HTTPException(status_code=502, detail="WhatsApp did not accept the message. Try again.")
    await audit("otp_sent", admin["id"], request)
    return {"message": "OTP sent on WhatsApp"}


@router.post("/verify-otp")
async def verify_otp(data: OtpStep, request: Request):
    invalid = HTTPException(status_code=401, detail="Wrong or expired OTP")
    admin = await panel().admins.find_one({"whatsapp_number": data.phone, "is_active": True})
    if not admin or _locked(admin) or not admin.get("otp_hash"):
        raise invalid
    now = datetime.utcnow()
    if admin["otp_expiry"] < now or admin.get("otp_tries", 0) >= MAX_FAILURES:
        raise invalid
    if not hmac.compare_digest(admin["otp_hash"], _otp_hash(admin["id"], data.otp)):
        await panel().admins.update_one({"id": admin["id"]}, {"$inc": {"otp_tries": 1}})
        await _failed(admin)
        await audit("signin_failed", admin["id"], request, step="otp")
        raise invalid
    # One use only: the OTP is removed in the same step that accepts it
    used = await panel().admins.update_one(
        {"id": admin["id"], "otp_hash": admin["otp_hash"]},
        {"$unset": {"otp_hash": "", "otp_expiry": "", "locked_until": ""}, "$set": {"failed_attempts": 0}},
    )
    if not used.modified_count:
        raise invalid
    expires = next_ist_midnight(now)
    session_id = str(uuid4())
    await panel().admin_sessions.insert_one(
        {"id": session_id, "admin_id": admin["id"], "created_at": now, "expires_at": expires, "revoked": False})
    token = jwt.encode({"sub": admin["id"], "sid": session_id, "aud": AUDIENCE, "exp": expires},
                       settings.admin_jwt_secret, algorithm="HS256")
    await audit("signin", admin["id"], request)
    return {"data": {"access_token": token, "expires_at": expires.isoformat() + "Z"}, "message": "Signed in"}


async def require_admin_session(credentials: HTTPAuthorizationCredentials = Depends(bearer)) -> dict:
    denied = HTTPException(status_code=401, detail="Please sign in again")
    try:
        payload = jwt.decode(credentials.credentials, settings.admin_jwt_secret, algorithms=["HS256"],
                             audience=AUDIENCE, options={"require_aud": True, "require_exp": True})
    except JWTError:
        raise denied
    session = await panel().admin_sessions.find_one({"id": payload.get("sid"), "revoked": False})
    if not session or session["expires_at"] <= datetime.utcnow():
        raise denied
    if not await panel().admins.find_one({"id": session["admin_id"], "is_active": True}, {"_id": 1}):
        raise denied
    return session


@router.post("/logout")
async def logout(request: Request, session: dict = Depends(require_admin_session)):
    await panel().admin_sessions.update_one({"id": session["id"]}, {"$set": {"revoked": True}})
    await audit("signout", session["admin_id"], request)
    return {"message": "Signed out"}
