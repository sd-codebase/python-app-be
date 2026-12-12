"""Server-driven screen settings.

The apps ship a built-in copy of the default screen, so an app with no saved config (or no network)
looks as it always did. Saving here changes it without a store release.

Only the block types and actions below exist. Apps skip a block type they do not know, so a new
one can be added without breaking older installs.
"""
from datetime import datetime
from typing import Annotated, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, HttpUrl


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PracticeAction(_Strict):
    type: Literal["practice"]
    mode: Literal["full", "subject", "chapter"]


class ScreenAction(_Strict):
    type: Literal["daily", "papers", "activities", "profile"]


class UrlAction(_Strict):
    type: Literal["url"]
    url: HttpUrl


Action = Union[PracticeAction, ScreenAction, UrlAction]
Icon = Literal["calendar-check", "file-text", "layers", "book", "list"]


class PracticeItem(_Strict):
    id: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    icon: Icon
    title: str = Field(min_length=1, max_length=60)
    subtitle: str = Field(default="", max_length=80)
    # live text the app fills in; `subtitle` is shown until it is available
    subtitle_from: Optional[Literal["daily", "papers"]] = None
    chip_from: Optional[Literal["daily"]] = None
    action: Action


class NoticesBlock(_Strict):
    type: Literal["notices"]


class PracticeBlock(_Strict):
    type: Literal["practice"]
    title: str = Field(min_length=1, max_length=60)
    layout: Literal["rows", "tiles"] = "rows"
    items: List[PracticeItem] = Field(min_length=1, max_length=12)


class RecentActivitiesBlock(_Strict):
    type: Literal["recent_activities"]
    title: str = Field(min_length=1, max_length=60)
    action_label: str = Field(default="See All", max_length=30)


class BannerBlock(_Strict):
    type: Literal["banner"]
    text: str = Field(min_length=1, max_length=200)
    tone: Literal["info", "warning", "success"] = "info"
    action_label: Optional[str] = Field(default=None, max_length=30)
    action: Optional[Action] = None


Block = Annotated[Union[NoticesBlock, PracticeBlock, RecentActivitiesBlock, BannerBlock],
                  Field(discriminator="type")]


class HomeScreen(_Strict):
    blocks: List[Block] = Field(min_length=1, max_length=20)


class Banners(_Strict):
    """Announcements on screens other than home."""
    papers: List[BannerBlock] = Field(default_factory=list, max_length=3)
    daily: List[BannerBlock] = Field(default_factory=list, max_length=3)
    result: List[BannerBlock] = Field(default_factory=list, max_length=3)


class MinVersion(_Strict):
    android: Optional[str] = Field(default=None, pattern=r"^\d+(\.\d+){0,2}$")
    ios: Optional[str] = Field(default=None, pattern=r"^\d+(\.\d+){0,2}$")


class StoreUrl(_Strict):
    android: Optional[HttpUrl] = None
    ios: Optional[HttpUrl] = None


_UNIT = r"^ca-app-pub-\d{16}/\d{10}$"


class AdUnits(_Strict):
    banner: Optional[str] = Field(default=None, pattern=_UNIT)
    rewarded: Optional[str] = Field(default=None, pattern=_UNIT)


class AdSettings(_Strict):
    """Unit ids left empty fall back to the ones built into the app."""
    banner_enabled: bool = True
    rewarded_enabled: bool = True
    android: AdUnits = Field(default_factory=AdUnits)
    ios: AdUnits = Field(default_factory=AdUnits)


class AppSettings(_Strict):
    min_version: MinVersion = Field(default_factory=MinVersion)
    update_message: Optional[str] = Field(default=None, max_length=200)
    store_url: StoreUrl = Field(default_factory=StoreUrl)
    ads: AdSettings = Field(default_factory=AdSettings)


class SaveUiConfig(_Strict):
    app: AppSettings = Field(default_factory=AppSettings)
    home: Optional[HomeScreen] = None
    banners: Optional[Banners] = None


class UiConfigState(BaseModel):
    version: int = 0
    app: AppSettings = Field(default_factory=AppSettings)
    home: Optional[HomeScreen] = None
    banners: Optional[Banners] = None


class AdminUiConfig(UiConfigState):
    updated_at: Optional[datetime] = None
