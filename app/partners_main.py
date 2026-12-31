"""The partners service. Run: uvicorn app.partners_main:app --port 8071 --host 127.0.0.1

Separate from app/main.py (students) and app/admin_main.py: own settings file (.env.partners.local)
and own database (partners). Used by partners.entrancemocktest.in and, server-to-server, by the app backends.
"""
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from app.partners import auth, internal, portal
from app.partners import db as pdb
from app.partners.config import settings


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        await pdb.ensure_indexes(pdb.database())
    except PyMongoError as e:  # the service still starts; requests answer 503 until Mongo is back
        print(f"[partners] could not create indexes: {type(e).__name__}")
    yield


app = FastAPI(title="Partners API", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.partners_allowed_origins.split(",") if o.strip()],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)
for router in (auth.router, portal.router, internal.router):
    app.include_router(router, prefix="/api")


@app.get("/api/health")
async def health():
    return {"ok": True}


@app.exception_handler(PyMongoError)
async def database_error(request: Request, exc: PyMongoError):
    return JSONResponse(status_code=503, content={"detail": {"code": "db_unavailable", "message": "Database not reachable. Try again."}})
