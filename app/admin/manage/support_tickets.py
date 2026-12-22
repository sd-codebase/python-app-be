# Admin copy of app/routes/support_tickets.py, owned by the admin dashboard
"""In-app support tickets: users send one request per 24 hours and see the replies;
admins list, reply to and close tickets.

The server fills in who the user is (id, name, WhatsApp number) from the login token;
the app only sends the platform and app details.
"""
import re
from datetime import datetime, timedelta
from typing import Optional
from uuid import uuid4

from pymongo.errors import DuplicateKeyError
from fastapi import APIRouter, Depends, HTTPException, Query, Request, status

from app.admin.db import get_database
from app.admin.manage.deps import get_current_active_user, require_admin
from app.models.response import APIResponse
from app.models.support_ticket import (
    COOLDOWN_HOURS,
    AdminTicket,
    AdminTicketCounts,
    AdminTicketList,
    CreateTicketRequest,
    MyTickets,
    ReplyRequest,
    TicketResponse,
    TicketStatus,
)
from app.utils.rate_limiter import limiter

router = APIRouter(prefix="/support", tags=["support"])
admin_router = APIRouter(prefix="/admin/support", tags=["admin-support"])

_HIDE = {"_id": 0}


def _user_view(doc: dict) -> dict:
    return TicketResponse(**doc).model_dump()


def _admin_view(doc: dict) -> dict:
    return AdminTicket(**doc).model_dump()


def _fmt_time(dt: datetime) -> str:
    """Shown to the user as UTC-based ISO; the app formats it in local time."""
    return dt.isoformat()


# ---------------------------------------------------------------- user


# ---------------------------------------------------------------- admin

@admin_router.get("/counts", response_model=APIResponse[AdminTicketCounts])
async def counts(admin_user: dict = Depends(require_admin)):
    db = get_database()
    out = {}
    for s in TicketStatus:
        out[s.value] = await db.support_tickets.count_documents({"status": s.value})
    return {"data": out, "message": "Support counts"}


@admin_router.get("/tickets", response_model=APIResponse[AdminTicketList])
async def list_tickets(
    status_filter: Optional[TicketStatus] = Query(None, alias="status"),
    q: Optional[str] = Query(None, max_length=60),
    skip: int = Query(0, ge=0),
    limit: int = Query(30, ge=1, le=100),
    admin_user: dict = Depends(require_admin),
):
    """Tickets, awaiting-reply first, then newest. `q` matches subject, name or WhatsApp number."""
    db = get_database()
    query: dict = {}
    if status_filter:
        query["status"] = status_filter.value
    if q and q.strip():
        rx = {"$regex": re.escape(q.strip()), "$options": "i"}
        query["$or"] = [{"subject": rx}, {"user_name": rx}, {"whatsapp_number": rx}]
    total = await db.support_tickets.count_documents(query)
    docs = await db.support_tickets.find(query, _HIDE).sort("created_at", -1).to_list(2000)
    rank = {TicketStatus.AWAITING_REPLY.value: 0, TicketStatus.REPLIED.value: 1, TicketStatus.CLOSED.value: 2}
    docs.sort(key=lambda d: rank.get(d["status"], 3))  # stable: newest-first kept inside each group
    page = docs[skip : skip + limit]
    return {"data": {"items": [_admin_view(d) for d in page], "total": total}, "message": "Support tickets"}


@admin_router.get("/tickets/{ticket_id}", response_model=APIResponse[AdminTicket])
async def get_ticket(ticket_id: str, admin_user: dict = Depends(require_admin)):
    db = get_database()
    doc = await db.support_tickets.find_one({"id": ticket_id}, _HIDE)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    return {"data": _admin_view(doc), "message": "Support ticket"}


@admin_router.get("/users/{user_id}/tickets", response_model=APIResponse[AdminTicketList])
async def user_tickets(user_id: str, admin_user: dict = Depends(require_admin)):
    """All requests from one user, so repeat issues are visible."""
    db = get_database()
    docs = await db.support_tickets.find({"user_id": user_id}, _HIDE).sort("created_at", -1).to_list(200)
    return {"data": {"items": [_admin_view(d) for d in docs], "total": len(docs)}, "message": "User requests"}


@admin_router.post("/tickets/{ticket_id}/reply", response_model=APIResponse[AdminTicket])
async def reply(ticket_id: str, data: ReplyRequest, admin_user: dict = Depends(require_admin)):
    db = get_database()
    now = datetime.utcnow()
    entry = {"id": str(uuid4()), "message": data.message, "author_id": admin_user["id"],
             "author_name": "Support team", "created_at": now}
    doc = await db.support_tickets.find_one_and_update(
        {"id": ticket_id},
        {
            "$push": {"replies": entry},
            "$set": {"status": TicketStatus.REPLIED.value, "has_unread_reply": True,
                     "last_reply_at": now, "closed_at": None},
        },
        projection=_HIDE,
        return_document=True,
    )
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    return {"data": _admin_view(doc), "message": "Reply sent"}


@admin_router.patch("/tickets/{ticket_id}/status", response_model=APIResponse[AdminTicket])
async def set_status(ticket_id: str, body: dict, admin_user: dict = Depends(require_admin)):
    """Close a request, or reopen it (back to Replied if it has replies, else Awaiting reply)."""
    db = get_database()
    action = (body or {}).get("status")
    doc = await db.support_tickets.find_one({"id": ticket_id}, _HIDE)
    if not doc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Request not found")
    if action == TicketStatus.CLOSED.value:
        update = {"status": TicketStatus.CLOSED.value, "closed_at": datetime.utcnow()}
    elif action in ("open", TicketStatus.AWAITING_REPLY.value, TicketStatus.REPLIED.value):
        update = {
            "status": TicketStatus.REPLIED.value if doc.get("replies") else TicketStatus.AWAITING_REPLY.value,
            "closed_at": None,
        }
    else:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail="Status must be closed or open")
    doc = await db.support_tickets.find_one_and_update(
        {"id": ticket_id}, {"$set": update}, projection=_HIDE, return_document=True
    )
    return {"data": _admin_view(doc), "message": "Status updated"}
