"""
Std 1-8 (APP_FOR=school18): up to 3 users per account, each with a fixed standard, and a 4-digit PIN.

Users are created during sign-up (POST /students/setup, with the PIN). Later the app (Profile, behind the PIN) can
add users up to 3 in all and rename them; a user's standard is fixed (support changes it, or deletes a user). The active user is sent by the app in the
X-Student-Id header, and get_current_active_user then scopes the user's data to that user (see dependencies.py).
"""

import re
from datetime import datetime, timedelta
from typing import List
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.config import settings
from app.database import get_database
from app.dependencies import get_current_account
from app.utils.school import is_multi_user
from app.models.response import APIResponse
from app.utils.otp import generate_otp, get_otp_expiry, is_otp_valid
from app.utils.rate_limiter import limiter
from app.utils.security import hash_password, verify_password
from app.utils.whatsapp import send_whatsapp_otp

router = APIRouter(prefix="/students", tags=["Students"])

MAX_STUDENTS = 3
PIN_RE = re.compile(r"^\d{4}$")
PIN_MAX_TRIES = 5
PIN_LOCK_MINUTES = 15


class StudentIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)
    course_id: str


class SetupRequest(BaseModel):
    students: List[StudentIn]
    pin: str


class RenameRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=40)


class PinRequest(BaseModel):
    pin: str


class PinResetVerifyRequest(BaseModel):
    otp: str
    pin: str


def _school_only():
    if not is_multi_user():
        raise HTTPException(status_code=404, detail="Not found")


def _view(s: dict) -> dict:
    return {"id": s["id"], "name": s["name"], "course_id": s["course_id"], "course_name": s.get("course_name"), "order": s.get("order", 0)}


async def list_students(db, user_id: str) -> List[dict]:
    return [_view(s) async for s in db.students.find({"user_id": user_id}, {"_id": 0}).sort("order", 1)]


def _check_pin_format(pin: str):
    if not PIN_RE.match(pin or ""):
        raise HTTPException(status_code=400, detail="PIN must be 4 digits")


@router.get("", response_model=APIResponse[dict])
async def get_students(user: dict = Depends(get_current_account)):
    """The account's users, and whether setup and the PIN are done."""
    _school_only()
    db = get_database()
    return {"data": {"setup_done": bool(user.get("students_setup_done")), "pin_set": bool(user.get("pin_hash")), "max": MAX_STUDENTS, "students": await list_students(db, user["id"])}, "message": "OK"}


@router.post("/setup", response_model=APIResponse[dict])
@limiter.limit("10/minute")
async def setup(request: Request, body: SetupRequest, user: dict = Depends(get_current_account)):
    """One time, at sign-up: create 1 to 3 users (name + standard) and set the PIN."""
    _school_only()
    db = get_database()
    if user.get("students_setup_done"):
        raise HTTPException(status_code=409, detail="Users are already set up. Contact us to make changes.")
    if not 1 <= len(body.students) <= MAX_STUDENTS:
        raise HTTPException(status_code=400, detail=f"Add 1 to {MAX_STUDENTS} users")
    _check_pin_format(body.pin)
    names = [s.name.strip() for s in body.students]
    if any(not n for n in names):
        raise HTTPException(status_code=400, detail="Enter a name for every user")
    courses = {c["id"]: c async for c in db.courses.find({"id": {"$in": [s.course_id for s in body.students]}}, {"_id": 0, "id": 1, "name": 1})}
    if any(s.course_id not in courses for s in body.students):
        raise HTTPException(status_code=400, detail="Choose a standard for every user")

    now = datetime.utcnow()
    docs = [
        {"id": str(uuid4()), "user_id": user["id"], "name": names[i], "course_id": s.course_id, "course_name": courses[s.course_id].get("name"), "order": i, "created_at": now}
        for i, s in enumerate(body.students)
    ]
    # Mark setup first (only if not yet done), so two quick requests can not both create users.
    res = await db.users.update_one(
        {"id": user["id"], "students_setup_done": {"$ne": True}},
        {"$set": {"students_setup_done": True, "pin_hash": hash_password(body.pin), "pin_failed": 0, "pin_locked_until": None, "updated_at": now}},
    )
    if res.modified_count == 0:
        raise HTTPException(status_code=409, detail="Users are already set up. Contact us to make changes.")
    await db.students.insert_many([dict(d) for d in docs])
    return {"data": {"students": [_view(d) for d in docs]}, "message": "Users created"}


def _setup_done(user: dict):
    if not user.get("students_setup_done"):
        raise HTTPException(status_code=400, detail="Add users first")


@router.post("/add", response_model=APIResponse[dict])
@limiter.limit("10/minute")
async def add_student(request: Request, body: StudentIn, user: dict = Depends(get_current_account)):
    """Profile: add one more user (name + standard, fixed for good), up to 3 in all."""
    _school_only()
    _setup_done(user)
    db = get_database()
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter a name")
    course = await db.courses.find_one({"id": body.course_id}, {"_id": 0, "id": 1, "name": 1})
    if not course:
        raise HTTPException(status_code=400, detail="Choose a standard")
    existing = await list_students(db, user["id"])
    if len(existing) >= MAX_STUDENTS:
        raise HTTPException(status_code=400, detail=f"You can add up to {MAX_STUDENTS} users")
    doc = {"id": str(uuid4()), "user_id": user["id"], "name": name, "course_id": course["id"], "course_name": course.get("name"),
           "order": max([s["order"] for s in existing], default=-1) + 1, "created_at": datetime.utcnow()}
    await db.students.insert_one(dict(doc))
    # Two quick taps could both pass the count check: keep the first 3 only.
    if await db.students.count_documents({"user_id": user["id"]}) > MAX_STUDENTS:
        await db.students.delete_one({"id": doc["id"]})
        raise HTTPException(status_code=400, detail=f"You can add up to {MAX_STUDENTS} users")
    return {"data": {"student": _view(doc), "students": await list_students(db, user["id"])}, "message": "User added"}


@router.patch("/{student_id}", response_model=APIResponse[dict])
@limiter.limit("20/minute")
async def rename_student(request: Request, student_id: str, body: RenameRequest, user: dict = Depends(get_current_account)):
    """Profile: change a user's name (the standard can not be changed here)."""
    _school_only()
    db = get_database()
    name = body.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Enter a name")
    res = await db.students.update_one({"id": student_id, "user_id": user["id"]}, {"$set": {"name": name, "updated_at": datetime.utcnow()}})
    if res.matched_count == 0:
        raise HTTPException(status_code=404, detail="This user is not in your account")
    return {"data": {"students": await list_students(db, user["id"])}, "message": "Name changed"}


@router.post("/pin/verify", response_model=APIResponse[dict])
@limiter.limit("20/minute")
async def verify_pin(request: Request, body: PinRequest, user: dict = Depends(get_current_account)):
    """Check the PIN. After 5 wrong tries the PIN is locked for 15 minutes."""
    _school_only()
    db = get_database()
    if not user.get("pin_hash"):
        raise HTTPException(status_code=400, detail="PIN is not set")
    locked = user.get("pin_locked_until")
    if locked and locked > datetime.utcnow():
        mins = max(1, int((locked - datetime.utcnow()).total_seconds() // 60) + 1)
        raise HTTPException(status_code=423, detail=f"Too many wrong tries. Try again after {mins} minutes.")
    if verify_password(body.pin or "", user["pin_hash"]):
        await db.users.update_one({"id": user["id"]}, {"$set": {"pin_failed": 0, "pin_locked_until": None}})
        return {"data": {"ok": True}, "message": "PIN correct"}
    failed = int(user.get("pin_failed") or 0) + 1
    update = {"pin_failed": failed}
    if failed >= PIN_MAX_TRIES:
        update = {"pin_failed": 0, "pin_locked_until": datetime.utcnow() + timedelta(minutes=PIN_LOCK_MINUTES)}
    await db.users.update_one({"id": user["id"]}, {"$set": update})
    if failed >= PIN_MAX_TRIES:
        raise HTTPException(status_code=423, detail=f"Too many wrong tries. Try again after {PIN_LOCK_MINUTES} minutes.")
    raise HTTPException(status_code=400, detail=f"Wrong PIN. {PIN_MAX_TRIES - failed} tries left.")


def _is_demo(user: dict) -> bool:
    return bool(settings.demo_whatsapp_number) and user.get("whatsapp_number") == settings.demo_whatsapp_number


@router.post("/pin/reset/send-otp", response_model=APIResponse[dict])
@limiter.limit("3/minute")
async def pin_reset_send_otp(request: Request, user: dict = Depends(get_current_account)):
    """Forgot PIN: send a WhatsApp OTP to the account's number."""
    _school_only()
    db = get_database()
    otp = settings.demo_otp if _is_demo(user) and settings.demo_otp else generate_otp()
    await db.users.update_one({"id": user["id"]}, {"$set": {"pin_otp_code": otp, "pin_otp_expiry": get_otp_expiry(), "pin_otp_tries": 0}})
    if not _is_demo(user):
        if not await send_whatsapp_otp(f"{user.get('country_code') or '91'}{user['whatsapp_number']}", otp):
            raise HTTPException(status_code=500, detail="Failed to send OTP. Please try again.")
    return {"data": {"phone": user.get("whatsapp_number")}, "message": "OTP sent"}


@router.post("/pin/reset/verify", response_model=APIResponse[dict])
@limiter.limit("10/minute")
async def pin_reset_verify(request: Request, body: PinResetVerifyRequest, user: dict = Depends(get_current_account)):
    """Forgot PIN: check the OTP and set the new PIN."""
    _school_only()
    db = get_database()
    _check_pin_format(body.pin)
    code, expiry = user.get("pin_otp_code"), user.get("pin_otp_expiry")
    if not code or not expiry or not is_otp_valid(expiry):
        raise HTTPException(status_code=400, detail="OTP has expired. Please request a new one.")
    if int(user.get("pin_otp_tries") or 0) >= 5:
        raise HTTPException(status_code=400, detail="Too many wrong tries. Please request a new OTP.")
    if body.otp != code:
        await db.users.update_one({"id": user["id"]}, {"$inc": {"pin_otp_tries": 1}})
        raise HTTPException(status_code=400, detail="Invalid OTP")
    await db.users.update_one(
        {"id": user["id"]},
        {"$set": {"pin_hash": hash_password(body.pin), "pin_failed": 0, "pin_locked_until": None, "pin_otp_code": None, "pin_otp_expiry": None, "updated_at": datetime.utcnow()}},
    )
    return {"data": {"ok": True}, "message": "PIN changed"}
