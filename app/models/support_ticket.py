from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

SUBJECT_MAX = 30
MESSAGE_MAX = 200
REPLY_MAX = 500
COOLDOWN_HOURS = 24


class TicketStatus(str, Enum):
    AWAITING_REPLY = "awaiting_reply"
    REPLIED = "replied"
    CLOSED = "closed"


class Platform(str, Enum):
    ANDROID = "android"
    IOS = "ios"


def _clean(value: str, label: str, maximum: int) -> str:
    value = " ".join((value or "").split()) if label == "Subject" else (value or "").strip()
    if not value:
        raise ValueError(f"{label} is required")
    if len(value) > maximum:
        raise ValueError(f"{label} can be up to {maximum} characters")
    return value


class CreateTicketRequest(BaseModel):
    subject: str
    message: str
    platform: Platform
    app: Optional[str] = Field(None, max_length=60)
    app_version: Optional[str] = Field(None, max_length=30)

    @field_validator("subject")
    @classmethod
    def _subject(cls, v):
        return _clean(v, "Subject", SUBJECT_MAX)

    @field_validator("message")
    @classmethod
    def _message(cls, v):
        return _clean(v, "Message", MESSAGE_MAX)


class ReplyRequest(BaseModel):
    message: str

    @field_validator("message")
    @classmethod
    def _message(cls, v):
        return _clean(v, "Reply", REPLY_MAX)


class TicketReply(BaseModel):
    id: str
    message: str
    author_name: str = "Support team"
    created_at: datetime


class TicketResponse(BaseModel):
    id: str
    subject: str
    message: str
    status: TicketStatus
    has_unread_reply: bool = False
    replies: List[TicketReply] = []
    created_at: datetime
    last_reply_at: Optional[datetime] = None


class MyTickets(BaseModel):
    tickets: List[TicketResponse]
    can_create: bool
    next_allowed_at: Optional[datetime] = None
    unread_count: int = 0


class AdminTicket(TicketResponse):
    user_id: str
    user_name: Optional[str] = None
    whatsapp_number: Optional[str] = None
    platform: Platform
    app: Optional[str] = None
    app_version: Optional[str] = None
    closed_at: Optional[datetime] = None


class AdminTicketList(BaseModel):
    items: List[AdminTicket]
    total: int


class AdminTicketCounts(BaseModel):
    awaiting_reply: int
    replied: int
    closed: int
