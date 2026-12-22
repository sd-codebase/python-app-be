"""In-app support tickets: users send one request per 24 hours and see the replies;
admins list, reply to and close tickets.

The server fills in who the user is (id, name, WhatsApp number) from the login token;
the app only sends the platform and app details.
"""
import re
from datetime import datetime, timedelta
from uuid import uuid4

from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.database import get_database
from app.dependencies import get_current_active_user
from app.models.response import APIResponse
from app.models.support_ticket import COOLDOWN_HOURS, CreateTicketRequest, MyTickets, TicketResponse, TicketStatus
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/support", tags=["support"])

_HIDE = {"_id": 0}


def _user_view(doc: dict) -> dict:
    return TicketResponse(**doc).model_dump()


def _fmt_time(dt: datetime) -> str:
    """Shown to the user as UTC-based ISO; the app formats it in local time."""
    return dt.isoformat()


# ---------------------------------------------------------------- user

@router.post("/tickets", response_model=APIResponse[TicketResponse], status_code=201)
@limiter.limit("10/minute")
async def create_ticket(
    request: Request,
    data: CreateTicketRequest,
    current_user: dict = Depends(get_current_active_user),
):
    """Send a support request. Only one request is allowed every 24 hours."""
    db = get_database()
    last = await db.support_tickets.find_one(
        {"user_id": current_user["id"]}, {"_id": 0, "created_at": 1}, sort=[("created_at", -1)]
    )
    now = datetime.utcnow()
    if last:
        allowed_at = last["created_at"] + timedelta(hours=COOLDOWN_HOURS)
        if allowed_at > now:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"You can send your next request after {_fmt_time(allowed_at)}",
                headers={"X-Next-Allowed-At": _fmt_time(allowed_at)},
            )

    # Atomic guard: the check above can race (two requests at the same instant). This claims the
    # user's 24h slot in one database operation; a unique index on support_limits.user_id makes the
    # loser fail instead of creating a second ticket.
    cutoff = now - timedelta(hours=COOLDOWN_HOURS)
    try:
        await db.support_limits.update_one(
            {"user_id": current_user["id"], "last_at": {"$lte": cutoff}},
            {"$set": {"last_at": now}},
            upsert=True,
        )
    except DuplicateKeyError:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="You can send only one request every 24 hours",
        )

    doc = {
        "id": str(uuid4()),
        "user_id": current_user["id"],
        "user_name": current_user.get("full_name"),
        "whatsapp_number": current_user.get("whatsapp_number"),
        "subject": data.subject,
        "message": data.message,
        "platform": data.platform.value,
        "app": data.app,
        "app_version": data.app_version,
        "status": TicketStatus.AWAITING_REPLY.value,
        "has_unread_reply": False,
        "replies": [],
        "created_at": now,
        "last_reply_at": None,
        "closed_at": None,
    }
    try:
        await db.support_tickets.insert_one(doc)
    except Exception:
        # Do not lock the user out for 24h when nothing was saved
        await db.support_limits.update_one({"user_id": current_user["id"]}, {"$set": {"last_at": cutoff}})
        raise
    return {"data": _user_view(doc), "message": "Request sent"}


@router.get("/tickets", response_model=APIResponse[MyTickets])
async def my_tickets(current_user: dict = Depends(get_current_active_user)):
    """My requests (newest first), replies included, and when I can send the next one."""
    db = get_database()
    docs = await db.support_tickets.find({"user_id": current_user["id"]}, _HIDE).sort("created_at", -1).to_list(200)
    now = datetime.utcnow()
    next_allowed = docs[0]["created_at"] + timedelta(hours=COOLDOWN_HOURS) if docs else None
    can_create = next_allowed is None or next_allowed <= now
    return {
        "data": {
            "tickets": [_user_view(d) for d in docs],
            "can_create": can_create,
            "next_allowed_at": None if can_create else next_allowed,
            "unread_count": sum(1 for d in docs if d.get("has_unread_reply")),
        },
        "message": "Support requests",
    }


@router.get("/unread", response_model=APIResponse[dict])
async def unread(current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    count = await db.support_tickets.count_documents({"user_id": current_user["id"], "has_unread_reply": True})
    return {"data": {"unread_count": count}, "message": "Unread replies"}


@router.post("/tickets/{ticket_id}/read", response_model=APIResponse[TicketResponse])
async def mark_read(ticket_id: str, current_user: dict = Depends(get_current_active_user)):
    db = get_database()
    doc = await db.support_tickets.find_one_and_update(
        {"id": ticket_id, "user_id": current_user["id"]},
        {"$set": {"has_unread_reply": False}},
        projection=_HIDE,
        return_document=True,
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    return {"data": _user_view(doc), "message": "Marked as read"}


# ---------------------------------------------------------------- admin
