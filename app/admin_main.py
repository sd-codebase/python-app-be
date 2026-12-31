"""The admin app. Run on the admin's own computer: uvicorn app.admin_main:app --port 8070 --host 127.0.0.1

It is separate from app/main.py (students): neither one loads the other's routes.
"""
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pymongo.errors import PyMongoError

from app.admin import ai_insights, auth, content, explorer, manage, overview, partners, payments, people, questions, subscriptions, switches
from app.admin.config import settings

app = FastAPI(title="Admin API", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.admin_allowed_origins.split(","),
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
for router in (auth.router, overview.router, questions.router, explorer.router, people.router, content.router, manage.router, ai_insights.router, payments.router, switches.router, subscriptions.router, partners.router):
    app.include_router(router, prefix="/api")


@app.exception_handler(PyMongoError)
async def database_error(request: Request, exc: PyMongoError):
    return JSONResponse(status_code=503, content={"detail": "Database not reachable or too slow. Check the SSH tunnel."})
