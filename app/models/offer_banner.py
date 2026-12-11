"""The "what we offer" banner shown on the sign-in screen (apps and web).

Text is optional: with no saved content the apps use the banner bundled in them.
`version` only goes up when an admin presses "Show again to everyone"; users who ticked
"Don't show this again" at an older version see the banner once more.
"""
from datetime import datetime
from enum import Enum
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator

HEADLINE_MAX = 40
COUNT_TEXT_MAX = 14
COUNT_LABEL_MAX = 30
ITEM_TITLE_MAX = 40
ITEM_SUBTITLE_MAX = 60
SOLUTIONS_TITLE_MAX = 40
SOLUTIONS_TEXT_MAX = 90
CHIP_MAX = 24
MAX_ITEMS = 5
MAX_CHIPS = 6


class OfferIcon(str, Enum):
    FILE = "file"
    LAYERS = "layers"
    BOOK = "book"
    CALENDAR = "calendar"
    CLOCK = "clock"
    CHECK = "check"


def _plain(value: str, label: str, maximum: int, required: bool = True) -> str:
    value = " ".join((value or "").split())
    if required and not value:
        raise ValueError(f"{label} is required")
    if len(value) > maximum:
        raise ValueError(f"{label} must be up to {maximum} characters")
    low = value.lower()
    if "<" in value or ">" in value or "http" in low or "www." in low:
        raise ValueError(f"{label} can't contain HTML or links")
    return value


class OfferItem(BaseModel):
    icon: OfferIcon = OfferIcon.CHECK
    title: str
    subtitle: str = ""

    @field_validator("title")
    @classmethod
    def _t(cls, v):
        return _plain(v, "Line title", ITEM_TITLE_MAX)

    @field_validator("subtitle")
    @classmethod
    def _s(cls, v):
        return _plain(v, "Line detail", ITEM_SUBTITLE_MAX, required=False)


class OfferContent(BaseModel):
    headline: str
    count_text: str = ""
    count_label: str = "practice questions"
    solutions_title: str = ""
    solutions_text: str = ""
    items: List[OfferItem] = Field(default_factory=list)
    chips: List[str] = Field(default_factory=list)

    @field_validator("headline")
    @classmethod
    def _h(cls, v):
        return _plain(v, "Headline", HEADLINE_MAX)

    @field_validator("count_text")
    @classmethod
    def _c(cls, v):
        return _plain(v, "Question count", COUNT_TEXT_MAX, required=False)

    @field_validator("count_label")
    @classmethod
    def _cl(cls, v):
        return _plain(v, "Count label", COUNT_LABEL_MAX, required=False)

    @field_validator("solutions_title")
    @classmethod
    def _st(cls, v):
        return _plain(v, "Solutions title", SOLUTIONS_TITLE_MAX, required=False)

    @field_validator("solutions_text")
    @classmethod
    def _sx(cls, v):
        return _plain(v, "Solutions text", SOLUTIONS_TEXT_MAX, required=False)

    @field_validator("items")
    @classmethod
    def _i(cls, v):
        if not 1 <= len(v) <= MAX_ITEMS:
            raise ValueError(f"Add 1 to {MAX_ITEMS} lines")
        return v

    @field_validator("chips")
    @classmethod
    def _ch(cls, v):
        if len(v) > MAX_CHIPS:
            raise ValueError(f"Up to {MAX_CHIPS} chips")
        return [_plain(c, "Chip", CHIP_MAX) for c in v]


class OfferBannerState(BaseModel):
    """What the apps and the website read. content=None means use the bundled banner."""
    enabled: bool = True
    version: int = 1
    content: Optional[OfferContent] = None


class AdminOfferBanner(OfferBannerState):
    updated_at: Optional[datetime] = None
    bumped_at: Optional[datetime] = None


class SaveOfferBanner(BaseModel):
    enabled: bool = True
    content: Optional[OfferContent] = None
