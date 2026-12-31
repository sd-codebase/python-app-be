"""Admin dashboard: Pro plans and prices per app, and one student's Pro status.

Plans and prices are typed settings in each app's own `feature_flags` collection, read by the app backend with
`get_setting` (no deploy or restart):
  sub_plans (json)  sub_trial_days_early (int)  sub_trial_days (int)  sub_early_bird_until (string, ISO date or "")
  GET /subscriptions/plans              every app: tier, the 4 plans, trial days, early-bird date (saved or default)
  GET /subscriptions/plans/{app}        one app
  PUT /subscriptions/plans/{app}        {plans, trial_days_early, trial_days, early_bird_until}

A student's Pro (`users.pro_until`, history in `subscriptions`); every change writes a `subscriptions` row with
source "admin" and goes to the admin audit:
  GET  /apps/{app}/users/{id}/pro               pro, pro_until, trial used, offer dismissed, history
  POST /apps/{app}/users/{id}/pro/add           {days, reason}  extends from max(now, pro_until)
  POST /apps/{app}/users/{id}/pro/end           {reason}        pro_until = now
  POST /apps/{app}/users/{id}/pro/offer-reset   shows the launch-offer card again
"""
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from pymongo.errors import OperationFailure

from app.admin.auth import audit, require_admin_session
from app.admin.db import ALL_APPS, any_app_db, any_edit_db
from app.admin.safe import clean

router = APIRouter(tags=["admin-subscriptions"], dependencies=[Depends(require_admin_session)])

PLAN_IDS = ("m1", "m3", "m6", "y1")
CODE_PLANS = ("m6", "y1")  # partner codes and prepaid seats are for these only
PLAN_NAMES = {"m1": "1 month", "m3": "3 months", "m6": "6 months", "y1": "1 year", "trial": "Free Pro trial", "seat": "Prepaid seat", "admin": "Admin"}

# app_for (the app's database name) -> price tier
TIERS = {
    "jee-mains": "A", "neet": "A", "jee-advanced": "A", "mht-cet-pcm": "A", "mht-cet-pcb": "A",
    "mpsc-gs": "B",
    "police-bharti": "C", "scholarship-4": "C", "scholarship-7": "C", "school-1-8": "C",
}


def _p(id_, days, show, sell, code=None, premium=None, earn=None):
    plan = {"id": id_, "days": days, "show": show, "sell": sell}
    if code is not None:
        plan.update({"code": code, "premium": premium, "earn": earn})
    return plan


# Same numbers as the app backend (app/utils/sub_plans.py DEFAULT_PLANS) and the partners service (app/partners/prices.py)
DEFAULT_PLANS = {
    "A": [_p("m1", 30, 399, 249), _p("m3", 91, 999, 599), _p("m6", 182, 1599, 949, 749, 549, 150), _p("y1", 365, 2499, 1499, 1199, 799, 300)],
    "B": [_p("m1", 30, 249, 149), _p("m3", 91, 699, 399), _p("m6", 182, 1099, 649, 549, 399, 115), _p("y1", 365, 1699, 999, 799, 549, 190)],
    "C": [_p("m1", 30, 199, 99), _p("m3", 91, 449, 249), _p("m6", 182, 599, 349, 299, 199, 75), _p("y1", 365, 899, 499, 399, 299, 75)],
}
DEFAULT_TRIAL_EARLY, DEFAULT_TRIAL = 10, 5
KEYS = ("sub_plans", "sub_trial_days_early", "sub_trial_days", "sub_early_bird_until")


def app_for(app: str) -> str:
    if app not in ALL_APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    return ALL_APPS[app][1]


def tier_of(app: str) -> str:
    return TIERS.get(app_for(app), "A")


@asynccontextmanager
async def may_write(what: str):
    """A missing database permission of the editing login becomes a clear message."""
    try:
        yield
    except OperationFailure as e:
        if e.code == 13:
            raise HTTPException(status_code=503, detail=f"The dashboard's editing login may not change {what} yet (database permission).")
        raise


def _whole(v, low=0, high=10**7) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and low <= v <= high


def valid_plans(plans: Any) -> List[dict]:
    """Exactly the 4 plans m1, m3, m6, y1, whole rupees; m6 and y1 also carry the code, premium and earn prices."""
    if not isinstance(plans, list) or sorted(str(p.get("id")) if isinstance(p, dict) else "" for p in plans) != sorted(PLAN_IDS):
        raise HTTPException(status_code=400, detail="Give the 4 plans m1, m3, m6 and y1, each once")
    by_id = {p["id"]: p for p in plans}
    out = []
    for pid in PLAN_IDS:
        p, name = by_id[pid], PLAN_NAMES[pid]
        if not _whole(p.get("days"), 1, 3660):
            raise HTTPException(status_code=400, detail=f"{name}: days must be a whole number from 1 to 3660")
        if not _whole(p.get("sell"), 1) or not _whole(p.get("show"), 1):
            raise HTTPException(status_code=400, detail=f"{name}: show and sell prices must be whole rupees above 0")
        if p["show"] < p["sell"]:
            raise HTTPException(status_code=400, detail=f"{name}: the crossed-out (show) price cannot be below the sell price")
        row = {"id": pid, "days": p["days"], "show": p["show"], "sell": p["sell"]}
        if pid in CODE_PLANS:
            for k in ("code", "premium", "earn"):
                if not _whole(p.get(k), 0):
                    raise HTTPException(status_code=400, detail=f"{name}: {k} price must be a whole number of rupees")
            if not 1 <= p["code"] <= p["sell"]:
                raise HTTPException(status_code=400, detail=f"{name}: the partner code price must be above 0 and not above the sell price")
            if not 1 <= p["premium"] <= p["code"]:
                raise HTTPException(status_code=400, detail=f"{name}: the Premium partner price must be above 0 and not above the code price")
            if p["earn"] > p["code"] - p["premium"]:
                raise HTTPException(status_code=400, detail=f"{name}: partner earning cannot be more than code price minus Premium price")
            row.update({"code": p["code"], "premium": p["premium"], "earn": p["earn"]})
        out.append(row)
    return out


def valid_date(value: Optional[str]) -> str:
    """An ISO date or date-time, or "" for no early bird."""
    value = (value or "").strip()
    if not value:
        return ""
    try:
        datetime.fromisoformat(value[:-1] + "+00:00" if value.endswith("Z") else value)
    except ValueError:
        raise HTTPException(status_code=400, detail="Early-bird end must be a date like 2027-01-20 (or empty for none)")
    return value


async def _read(app: str) -> Dict[str, Any]:
    docs = {d["key"]: d async for d in any_app_db(app).feature_flags.find({"key": {"$in": list(KEYS)}}, {"_id": 0})}
    tier = tier_of(app)

    def saved(key, check):
        d = docs.get(key)
        if not d or "value" not in d:
            return None
        try:
            return check(d["value"])
        except HTTPException:
            return None

    plans = saved("sub_plans", valid_plans)
    early = saved("sub_trial_days_early", lambda v: v if _whole(v, 0, 365) else None)
    trial = saved("sub_trial_days", lambda v: v if _whole(v, 0, 365) else None)
    until = saved("sub_early_bird_until", lambda v: valid_date(v) if isinstance(v, str) else None)
    return {
        "app": app, "name": ALL_APPS[app][0], "app_for": app_for(app), "tier": tier,
        "plans": plans or DEFAULT_PLANS[tier], "trial_days_early": DEFAULT_TRIAL_EARLY if early is None else early,
        "trial_days": DEFAULT_TRIAL if trial is None else trial, "early_bird_until": until or "",
        "is_default": {"plans": plans is None, "trial_days_early": early is None, "trial_days": trial is None, "early_bird_until": until is None},
    }


@router.get("/subscriptions/plans")
async def all_plans():
    rows = []
    for app in ALL_APPS:
        try:
            rows.append(await _read(app))
        except Exception as e:  # one unreachable app must not hide the others
            rows.append({"app": app, "name": ALL_APPS[app][0], "app_for": app_for(app), "tier": tier_of(app), "error": type(e).__name__})
    return {"data": rows}


@router.get("/subscriptions/plans/{app}")
async def one_plans(app: str):
    app_for(app)
    return {"data": await _read(app)}


class PlansBody(BaseModel):
    plans: List[dict]
    trial_days_early: int = Field(..., ge=0, le=365)
    trial_days: int = Field(..., ge=0, le=365)
    early_bird_until: str = Field("", max_length=40)


@router.put("/subscriptions/plans/{app}")
async def save_plans(app: str, body: PlansBody, request: Request, session: dict = Depends(require_admin_session)):
    app_for(app)
    values = {"sub_plans": ("json", valid_plans(body.plans)), "sub_trial_days_early": ("int", body.trial_days_early),
              "sub_trial_days": ("int", body.trial_days), "sub_early_bird_until": ("string", valid_date(body.early_bird_until))}
    before = await _read(app)
    now = datetime.utcnow()
    async with may_write("settings in this app"):
        for key, (type_, value) in values.items():
            await any_edit_db(app).feature_flags.update_one(
                {"key": key}, {"$set": {"key": key, "type": type_, "value": value, "updated_at": now, "updated_by": str(session["admin_id"])},
                               "$setOnInsert": {"enabled": True}}, upsert=True)
    await audit("sub_plans_saved", session["admin_id"], request, app=app,
                old={k: before[k] for k in ("plans", "trial_days_early", "trial_days", "early_bird_until")},
                new={k: v[1] for k, v in values.items()})
    return {"data": await _read(app), "message": f"Saved for {ALL_APPS[app][0]}. The app uses it at once."}


# ---------- one student's Pro ----------
# Row shape and grant steps as the app backend (app/utils/subscriptions.py `grant`): the row is written `pending`, then
# users.pro_until moves once (compare-and-set on the old value, the row id pushed to `sub_applied`), then the row is made
# `active` with its real start and end. The backend never recomputes pro_until from rows, so "end Pro" (pro_until = now)
# stays ended. Pro belongs to the signed-in account (Std 1-8: `account_id`, not one of its users).

def _utc(v) -> Optional[datetime]:
    return v.replace(tzinfo=None) if isinstance(v, datetime) else None


FIELDS = {"_id": 0, "id": 1, "account_id": 1, "full_name": 1, "pro_until": 1, "trial_used_at": 1, "offer_dismissed_at": 1}


async def _user(app: str, user_id: str) -> dict:
    """The account that holds Pro for this user."""
    app_for(app)
    db = any_app_db(app)
    user = await db.users.find_one({"id": user_id}, FIELDS)
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    acc = user.get("account_id")
    if acc and acc != user_id:
        user = await db.users.find_one({"id": acc}, FIELDS) or user
    return user


async def _pro(app: str, user_id: str) -> dict:
    user = await _user(app, user_id)
    until = _utc(user.get("pro_until"))
    history = await any_app_db(app).subscriptions.find({"user_id": user["id"], "status": {"$in": ["active", None]}}, {"_id": 0}
                                                       ).sort("created_at", -1).limit(200).to_list(200)
    return clean({"pro": bool(until and until > datetime.utcnow()), "pro_until": until, "trial_used_at": user.get("trial_used_at"),
                  "offer_dismissed_at": user.get("offer_dismissed_at"), "history": history, "account_id": user["id"]})


@router.get("/apps/{app}/users/{user_id}/pro")
async def pro_status(app: str, user_id: str):
    return {"data": await _pro(app, user_id)}


class AddDays(BaseModel):
    days: int = Field(..., ge=1, le=3660)
    reason: str = Field(..., min_length=3, max_length=200)


class Reason(BaseModel):
    reason: str = Field(..., min_length=3, max_length=200)


async def _change(app: str, account: str, days: Optional[int], reason: str, by: str):
    """days > 0 adds Pro days from max(now, pro_until); days None ends Pro now. Returns (old, start, end, row)."""
    db = any_edit_db(app)
    now = datetime.utcnow()
    rid = str(uuid.uuid4())
    row = {"id": rid, "user_id": account, "plan_id": "admin", "days": days or 0, "source": "admin", "txn_id": f"admin-{rid}",
           "amount": 0, "status": "pending", "created_at": now, "reason": reason, "by": by, "action": "add" if days else "end"}
    async with may_write("Pro in this app"):
        await db.subscriptions.insert_one(dict(row))
        for _ in range(10):
            user = await db.users.find_one({"id": account}, {"_id": 0, "pro_until": 1}) or {}
            current = user.get("pro_until")
            old = _utc(current)
            if days:
                start = old if old and old > now else now
                end = start + timedelta(days=days)
            else:
                if not old or old <= now:
                    await db.subscriptions.update_one({"id": rid}, {"$set": {"status": "cancelled"}})
                    raise HTTPException(status_code=400, detail="This user is not Pro")
                start = end = now
                row["days"] = -((old - now).days + (1 if (old - now).seconds else 0))
            res = await db.users.update_one({"id": account, "pro_until": current},
                                            {"$set": {"pro_until": end, "updated_at": now}, "$push": {"sub_applied": rid}})
            if res.modified_count == 1:
                break
        else:
            await db.subscriptions.update_one({"id": rid}, {"$set": {"status": "cancelled"}})
            raise HTTPException(status_code=409, detail="Pro changed at the same moment, try again")
        await db.subscriptions.update_one({"id": rid}, {"$set": {"status": "active", "start": start, "end": end, "days": row["days"]}})
    return old, start, end, {**row, "status": "active", "start": start, "end": end}


@router.post("/apps/{app}/users/{user_id}/pro/add")
async def add_days(app: str, user_id: str, body: AddDays, request: Request, session: dict = Depends(require_admin_session)):
    account = (await _user(app, user_id))["id"]
    old, _start, end, row = await _change(app, account, body.days, body.reason, str(session["admin_id"]))
    await audit("pro_days_added", session["admin_id"], request, app=app, user_id=account, days=body.days, reason=body.reason,
                subscription_id=row["id"], old=old.isoformat() if old else None, new=end.isoformat())
    return {"data": await _pro(app, user_id), "message": f"Pro until {end:%d %b %Y}"}


@router.post("/apps/{app}/users/{user_id}/pro/end")
async def end_pro(app: str, user_id: str, body: Reason, request: Request, session: dict = Depends(require_admin_session)):
    account = (await _user(app, user_id))["id"]
    old, _start, _end, row = await _change(app, account, None, body.reason, str(session["admin_id"]))
    await audit("pro_ended", session["admin_id"], request, app=app, user_id=account, reason=body.reason, subscription_id=row["id"],
                old=old.isoformat() if old else None)
    return {"data": await _pro(app, user_id), "message": "Pro ended"}


@router.post("/apps/{app}/users/{user_id}/pro/offer-reset")
async def reset_offer(app: str, user_id: str, request: Request, session: dict = Depends(require_admin_session)):
    user = await _user(app, user_id)
    async with may_write("users in this app"):
        await any_edit_db(app).users.update_one({"id": user["id"]}, {"$unset": {"offer_dismissed_at": ""}})
    await audit("pro_offer_reset", session["admin_id"], request, app=app, user_id=user["id"], old=clean(user.get("offer_dismissed_at")))
    return {"data": await _pro(app, user_id), "message": "The launch-offer card will show again"}
