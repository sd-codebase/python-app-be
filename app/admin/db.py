"""One MongoDB connection for all apps. The database user can only read the app databases."""
import asyncio
from contextvars import ContextVar

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from app.admin.config import settings

# key: (name shown, database, app id used by the question renderer)
# The school apps are left out until their data is fixed (owner, 2026-12-22)
APPS = {
    "jeemain": ("JEE Main", "jee-mains", "jeemains"),
    "neet": ("NEET", "neet", "neet"),
    "jeeadvanced": ("JEE Advanced", "jee-advanced", "jeeadvanced"),
    "mpsc": ("MPSC", "mpsc-gs", "mpscgs"),
    "mhtcetmedical": ("MHT-CET Medical", "mht-cet-pcb", "mhtcetpcb"),
    "mhtcetengineering": ("MHT-CET Engineering", "mht-cet-pcm", "mhtcetpcm"),
    "policebharti": ("Police Bharti", "police-bharti", "policebharti"),
}

# The school apps, for pages that cover every app (Switches). Their other data stays out of the pages above.
SCHOOL_APPS = {
    "std4": ("Std 4", "scholarship-4", "scholarship4"),
    "std7": ("Std 7", "scholarship-7", "scholarship7"),
    "std18": ("Std 1-8", "school-1-8", "school18"),
}
ALL_APPS = {**APPS, **SCHOOL_APPS}

# Heavy scans run one at a time: several at once froze the server on 2026-12-21
heavy = asyncio.Lock()

_client = None


def client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(settings.admin_mongodb_url, maxPoolSize=5, serverSelectionTimeoutMS=8000)
    return _client


def panel():
    return client()[settings.admin_database_name]


def app_db(app: str):
    if app not in APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    return client()[APPS[app][1]]


# The editing connection is a second database user that may write only what the admin actions change
_edit_client = None
_bound: ContextVar = ContextVar("admin_edit_db")


def _editor() -> AsyncIOMotorClient:
    global _edit_client
    if not settings.admin_mongodb_edit_url:
        raise HTTPException(status_code=503, detail="Editing is not set up")
    if _edit_client is None:
        _edit_client = AsyncIOMotorClient(settings.admin_mongodb_edit_url, maxPoolSize=5, serverSelectionTimeoutMS=8000)
    return _edit_client


def edit_db(app: str):
    if app not in APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    return _editor()[APPS[app][1]]


def any_app_db(app: str):
    """Read-only database of any of the 10 apps, school apps included."""
    if app not in ALL_APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    return client()[ALL_APPS[app][1]]


def any_edit_db(app: str):
    """Editing database of any of the 10 apps, school apps included."""
    if app not in ALL_APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    return _editor()[ALL_APPS[app][1]]


def partners_db():
    """The partners portal database (partners, codes, sales, seats). Read and written with the editing connection."""
    return _editor()[settings.admin_partners_database_name]


def use_for_editing(app: str) -> None:
    _bound.set(edit_db(app))


def get_database():
    """What the copied admin routes call: the app picked for this request."""
    return _bound.get()
