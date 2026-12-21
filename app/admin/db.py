"""One MongoDB connection for all apps. The database user can only read the app databases."""
import asyncio
from contextvars import ContextVar

from fastapi import HTTPException
from motor.motor_asyncio import AsyncIOMotorClient

from app.admin.config import settings

# key: (name shown, database, app id used by the question renderer)
APPS = {
    "jeemain": ("JEE Main", "jee-mains", "jeemains"),
    "neet": ("NEET", "neet", "neet"),
    "jeeadvanced": ("JEE Advanced", "jee-advanced", "jeeadvanced"),
    "mpsc": ("MPSC", "mpsc-gs", "mpscgs"),
    "mhtcetmedical": ("MHT-CET Medical", "mht-cet-pcb", "mhtcetpcb"),
    "mhtcetengineering": ("MHT-CET Engineering", "mht-cet-pcm", "mhtcetpcm"),
    "policebharti": ("Police Bharti", "police-bharti", "policebharti"),
    "std4": ("Std 4", "scholarship-4", "scholarship4"),
    "std7": ("Std 7", "scholarship-7", "scholarship7"),
    "school18": ("Std 1-8", "school-1-8", "school18"),
}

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


def edit_db(app: str):
    global _edit_client
    if app not in APPS:
        raise HTTPException(status_code=404, detail="Unknown app")
    if not settings.admin_mongodb_edit_url:
        raise HTTPException(status_code=503, detail="Editing is not set up")
    if _edit_client is None:
        _edit_client = AsyncIOMotorClient(settings.admin_mongodb_edit_url, maxPoolSize=5, serverSelectionTimeoutMS=8000)
    return _edit_client[APPS[app][1]]


def use_for_editing(app: str) -> None:
    _bound.set(edit_db(app))


def get_database():
    """What the copied admin routes call: the app picked for this request."""
    return _bound.get()
