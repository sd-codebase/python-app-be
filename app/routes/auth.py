import asyncio
import re
from datetime import datetime, timedelta
from uuid import uuid4
from typing import Optional
from fastapi import APIRouter, HTTPException, Depends, status, Request, Query
from fastapi.security import HTTPAuthorizationCredentials
from pymongo import ReturnDocument

from app.database import get_database
from app.utils.rate_limiter import limiter
from app.models.response import APIResponse
from app.models.user import (
    SendWhatsAppOTPRequest,
    VerifyWhatsAppOTPRequest,
    VerifyWhatsAppOTPResponse,
    CompleteRegistrationRequest,
    UpdateWhatsAppRequest,
    VerifyUpdateWhatsAppRequest,
    UpdateNameRequest,
    TokenResponse,
    UserResponse,
    UserRole,
)
from app.utils.security import create_access_token
from app.utils.otp import generate_otp, get_otp_expiry, is_otp_valid
from app.utils.whatsapp import send_whatsapp_otp
from app.utils.sms import load_sms_config, send_sms_otp
from app.dependencies import get_current_active_user, security
from app.config import settings

router = APIRouter(prefix="/auth", tags=["auth"])

MAX_OTP_TRIES = 5
SMS_GAP_SECONDS = 60  # at most one SMS per number per minute (each SMS costs money)


async def count_otp_try(db, query: dict) -> int:
    """Count one guess against the user's current OTP. The count is one atomic step, so
    many guesses sent at the same moment still add up. After MAX_OTP_TRIES wrong guesses the OTP is cancelled."""
    user = await db.users.find_one_and_update(query, {"$inc": {"otp_attempts": 1}}, return_document=ReturnDocument.AFTER)
    tries = (user or {}).get("otp_attempts") or 0
    if tries > MAX_OTP_TRIES:
        await cancel_otp(db, query)
    return tries


async def cancel_otp(db, query: dict):
    await db.users.update_one(query, {"$set": {"otp_code": None, "otp_expiry": None}})
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many wrong attempts. Please request a new OTP.",
    )


def new_user_doc(phone: str, now: datetime, otp: Optional[str] = None, otp_expiry: Optional[datetime] = None) -> dict:
    """The user document sign-up creates (unverified until the OTP and the name are given). The partners portal's
    register-pro (app/routes/subscriptions.py) creates users from this same document."""
    return {
        "id": str(uuid4()),
        "full_name": "User",
        "email": f"wa_{phone}@whatsapp.local",
        "password_hash": None,
        "role": UserRole.USER,
        "user_type": "regular",
        "plan": "Free",
        "is_active": False,
        "is_verified": False,
        "whatsapp_number": phone,
        "country_code": "91",
        "otp_code": otp,
        "otp_expiry": otp_expiry,
        "otp_attempts": 0,
        "created_at": now,
        "updated_at": now,
    }


@router.post("/send-whatsapp-otp", response_model=APIResponse)
@limiter.limit("3/minute")
async def send_otp(request: Request, data: SendWhatsAppOTPRequest):
    """Send OTP to WhatsApp number. Creates unverified user if not exists."""
    db = get_database()
    now = datetime.utcnow()
    phone = data.phone
    full_phone = f"91{phone}"

    # Find user by whatsapp_number
    existing_user = await db.users.find_one({"whatsapp_number": phone})

    otp = generate_otp()

    if existing_user:
        # Update OTP on existing user
        await db.users.update_one(
            {"whatsapp_number": phone},
            {
                "$set": {
                    "otp_code": otp,
                    "otp_expiry": get_otp_expiry(),
                    "otp_attempts": 0,
                    "updated_at": now,
                }
            }
        )
    else:
        # Create new unverified user
        user_doc = new_user_doc(phone, now, otp, get_otp_expiry())
        await db.users.insert_one(user_doc)

    # Skip sending OTP for demo account
    is_demo = settings.demo_whatsapp_number and phone == settings.demo_whatsapp_number
    if not is_demo:
        user = existing_user or user_doc
        use_sms = await sms_allowed(db, user, phone, now)
        if use_sms:
            sms_config = await load_sms_config(db)
            sent_wa, sent_sms = await asyncio.gather(send_whatsapp_otp(full_phone, otp), send_sms_otp(phone, otp, sms_config))
        else:
            sent_wa, sent_sms = await send_whatsapp_otp(full_phone, otp), False
        if not (sent_wa or sent_sms):
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Failed to send OTP. Please try again."
            )
        if sent_sms and not sent_wa:
            return {"data": None, "message": "OTP sent by SMS"}

    return {
        "data": None,
        "message": "OTP sent to WhatsApp"
    }


async def sms_allowed(db, user: dict, phone: str, now: datetime) -> bool:
    """SMS goes out only when the `sms_otp` flag (admin dashboard) is on for this user,
    and at most once per SMS_GAP_SECONDS per number. The gap is claimed in one atomic step."""
    from app.routes.feature_flags import flag_on
    if not await flag_on(db, "sms_otp", user):
        return False
    claimed = await db.users.update_one(
        {"whatsapp_number": phone, "$or": [
            {"sms_otp_sent_at": None},
            {"sms_otp_sent_at": {"$lt": now - timedelta(seconds=SMS_GAP_SECONDS)}},
        ]},
        {"$set": {"sms_otp_sent_at": now}},
    )
    return claimed.modified_count == 1


@router.post("/verify-whatsapp-otp", response_model=APIResponse[VerifyWhatsAppOTPResponse])
@limiter.limit("10/minute")
async def verify_whatsapp_otp(request: Request, body: VerifyWhatsAppOTPRequest):
    """Verify WhatsApp OTP. Returns token for existing users, is_new_user flag for new users."""
    db = get_database()

    user = await db.users.find_one({"whatsapp_number": body.phone})
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found. Please request OTP first."
        )

    is_demo = (
        settings.demo_whatsapp_number
        and body.phone == settings.demo_whatsapp_number
    )

    if is_demo:
        # Demo account: verify against hardcoded OTP only
        if body.otp != settings.demo_otp:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid OTP"
            )
    else:
        tries = await count_otp_try(db, {"whatsapp_number": body.phone})

        if not user.get("otp_code") or not user.get("otp_expiry"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No OTP requested"
            )

        if not is_otp_valid(user["otp_expiry"]):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="OTP has expired"
            )

        if user["otp_code"] != body.otp:
            if tries >= MAX_OTP_TRIES:
                await cancel_otp(db, {"whatsapp_number": body.phone})
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid OTP"
            )

    # Clear OTP
    await db.users.update_one(
        {"whatsapp_number": body.phone},
        {
            "$set": {
                "otp_code": None,
                "otp_expiry": None,
                "otp_attempts": 0,
                "updated_at": datetime.utcnow(),
            }
        }
    )

    # Check if this is a verified (existing) user
    if user.get("is_verified"):
        # Existing user — return token
        if not user.get("is_active"):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Account is deactivated"
            )

        access_token = create_access_token(user["id"], user["role"])
        return {
            "data": {
                "is_new_user": False,
                "access_token": access_token,
                "token_type": "bearer",
                "role": user["role"],
            },
            "message": "Login successful"
        }
    else:
        # New user — mark active but not verified yet (needs name)
        await db.users.update_one(
            {"whatsapp_number": body.phone},
            {"$set": {"is_active": True, "updated_at": datetime.utcnow()}}
        )
        return {
            "data": {
                "is_new_user": True,
            },
            "message": "OTP verified. Please complete registration."
        }


@router.post("/complete-registration", response_model=APIResponse[TokenResponse])
@limiter.limit("10/minute")
async def complete_registration(request: Request, body: CompleteRegistrationRequest):
    """Complete registration for new users by setting their name."""
    db = get_database()

    user = await db.users.find_one({"whatsapp_number": body.phone})
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found"
        )

    if user.get("is_verified"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="User already registered"
        )

    if not user.get("is_active"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Please verify OTP first"
        )

    # Set name and mark verified
    await db.users.update_one(
        {"whatsapp_number": body.phone},
        {
            "$set": {
                "full_name": body.full_name,
                "is_verified": True,
                "updated_at": datetime.utcnow(),
            }
        }
    )

    access_token = create_access_token(user["id"], user["role"])

    return {
        "data": {
            "access_token": access_token,
            "token_type": "bearer",
            "role": user["role"],
        },
        "message": "Registration complete"
    }


@router.post("/update-whatsapp", response_model=APIResponse)
@limiter.limit("3/minute")
async def update_whatsapp(
    request: Request,
    data: UpdateWhatsAppRequest,
    current_user: dict = Depends(get_current_active_user)
):
    """Send OTP to a new WhatsApp number for updating."""
    db = get_database()
    phone = data.phone

    # Check if number already taken by another user
    existing = await db.users.find_one({"whatsapp_number": phone})
    if existing and existing["id"] != current_user["id"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This WhatsApp number is already associated with another account"
        )

    otp = generate_otp()
    full_phone = f"91{phone}"

    await db.users.update_one(
        {"id": current_user["id"]},
        {
            "$set": {
                "pending_whatsapp_number": phone,
                "otp_code": otp,
                "otp_expiry": get_otp_expiry(),
                "otp_attempts": 0,
                "updated_at": datetime.utcnow(),
            }
        }
    )

    sent = await send_whatsapp_otp(full_phone, otp)
    if not sent:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to send OTP. Please try again."
        )

    return {
        "data": None,
        "message": "OTP sent to new WhatsApp number"
    }


@router.post("/verify-update-whatsapp", response_model=APIResponse)
@limiter.limit("10/minute")
async def verify_update_whatsapp(
    request: Request,
    data: VerifyUpdateWhatsAppRequest,
    current_user: dict = Depends(get_current_active_user)
):
    """Verify OTP and update WhatsApp number."""
    db = get_database()

    user = await db.users.find_one({"id": current_user["id"]})

    if not user.get("pending_whatsapp_number"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No WhatsApp number update requested"
        )

    tries = await count_otp_try(db, {"id": current_user["id"]})

    if user["pending_whatsapp_number"] != data.phone:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Phone number does not match pending update"
        )

    if not user.get("otp_code") or not user.get("otp_expiry"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No OTP requested"
        )

    if not is_otp_valid(user["otp_expiry"]):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="OTP has expired"
        )

    if user["otp_code"] != data.otp:
        if tries >= MAX_OTP_TRIES:
            await cancel_otp(db, {"id": current_user["id"]})
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid OTP"
        )

    await db.users.update_one(
        {"id": current_user["id"]},
        {
            "$set": {
                "whatsapp_number": data.phone,
                "country_code": "91",
                "pending_whatsapp_number": None,
                "otp_code": None,
                "otp_expiry": None,
                "otp_attempts": 0,
                "updated_at": datetime.utcnow(),
            }
        }
    )

    return {
        "data": None,
        "message": "WhatsApp number updated successfully"
    }


@router.post("/update-name", response_model=APIResponse)
async def update_name(
    data: UpdateNameRequest,
    current_user: dict = Depends(get_current_active_user)
):
    """Update user's full name."""
    db = get_database()

    await db.users.update_one(
        {"id": current_user["id"]},
        {
            "$set": {
                "full_name": data.full_name,
                "updated_at": datetime.utcnow(),
            }
        }
    )

    return {
        "data": None,
        "message": "Name updated successfully"
    }


@router.get("/me", response_model=APIResponse[UserResponse], response_model_exclude_unset=True)
async def get_me(
    request: Request,
    version: Optional[str] = Query(None, max_length=20),
    platform: Optional[str] = Query(None, max_length=10),
    current_user: dict = Depends(get_current_active_user),
):
    """Get current user profile. `version` and `platform` are optional (new apps send them so settings can target them)."""
    from app.routes.feature_flags import effective_flag, get_setting
    db = get_database()

    # Get examYear from app_metadata collection
    app_metadata = await db.app_metadata.find_one({})
    exam_year = app_metadata.get("examYear") if app_metadata else None
    ads_disabled = app_metadata.get("ads_disabled", False) if app_metadata else False
    ads_cooling_period_minutes = app_metadata.get("ads_cooling_period_minutes", 10) if app_metadata else 10
    # Settings (feature_flags collection) win over the old app_metadata values when they exist
    ads_disabled = await effective_flag(db, "ads_disabled", ads_disabled, current_user, version, platform)
    # ads_android_only: ads only in the Android app (e.g. while the iOS app is in App Review). Android is the app's
    # X-App-Platform header or, for older builds that don't send it, the okhttp User-Agent. iOS, web and anything
    # unknown get no ads.
    if not ads_disabled and app_metadata and app_metadata.get("ads_android_only"):
        ua = request.headers.get("user-agent", "").lower()
        p = (request.headers.get("x-app-platform") or platform or "").lower()
        if not (p == "android" or (not p and "okhttp" in ua)):
            ads_disabled = True
    ads_cooling_period_minutes = await get_setting(db, "ads_cooling_period_minutes", ads_cooling_period_minutes, current_user, version, platform)
    exam_year = await get_setting(db, "exam_year", exam_year, current_user, version, platform)

    # Get course name from courses collection
    course = await db.courses.find_one({})
    course_name = course.get("name") if course else None

    # Calculate planExpiry as created_at + 91 days
    created_at = current_user.get("created_at")
    plan_expiry = created_at + timedelta(days=91) if created_at else None

    from app.utils.subscriptions import pro_fields
    pro = await pro_fields(db, current_user, request)  # {} while the `subscriptions` flag is off

    return {
        "data": {
            **pro,
            "id": current_user["id"],
            "full_name": current_user["full_name"],
            "email": current_user["email"],
            "role": current_user["role"],
            "user_type": current_user.get("user_type", "regular"),
            "plan": current_user.get("plan", "Free"),
            "is_active": current_user["is_active"],
            "is_verified": current_user["is_verified"],
            "created_at": current_user["created_at"],
            "updated_at": current_user["updated_at"],
            "exam_year": exam_year,
            "plan_expiry": plan_expiry,
            "course_name": course_name,
            "ads_disabled": ads_disabled,
            "ads_cooling_period_minutes": ads_cooling_period_minutes,
            "whatsapp_number": current_user.get("whatsapp_number"),
            "country_code": current_user.get("country_code"),
        },
        "message": "User profile retrieved successfully"
    }


@router.post("/logout", response_model=APIResponse)
async def logout(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: dict = Depends(get_current_active_user)
):
    """Logout and invalidate the current token."""
    db = get_database()

    # Add token to blacklist
    await db.blacklisted_tokens.insert_one({
        "token": credentials.credentials,
        "user_id": current_user["id"],
        "blacklisted_at": datetime.utcnow(),
    })

    return {
        "data": None,
        "message": "Logged out successfully"
    }


@router.delete("/delete-my-account", response_model=APIResponse)
async def delete_my_account(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    current_user: dict = Depends(get_current_active_user)
):
    """Deactivate the current user's account. User will no longer be able to login."""
    db = get_database()
    user_id = current_user["id"]

    # Deactivate the user account
    await db.users.update_one(
        {"id": user_id},
        {
            "$set": {
                "is_active": False,
                "updated_at": datetime.utcnow(),
            }
        }
    )

    # Blacklist the current token to log them out immediately
    await db.blacklisted_tokens.insert_one({
        "token": credentials.credentials,
        "user_id": user_id,
        "blacklisted_at": datetime.utcnow(),
    })

    return {
        "data": None,
        "message": "Account deactivated successfully"
    }
