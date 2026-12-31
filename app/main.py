from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from app.config import settings
from app.database import connect_to_mongo, close_mongo_connection
from app.utils.rate_limiter import limiter
from app.routes import (
    courses_router,
    subjects_router,
    chapters_router,
    topics_router,
    auth_router,
    user_tests_router,
    set_tests_router,
    predefined_tests_router,
    test_attempts_router,
    public_router,
    public_solutions_router,
    pyq_router,
    public_render_router,
    dpp_router,
    features_router,
    share_router,
    exam_configs_router,
    global_notifications_router,
    activity_logs_router,
    question_reports_router,
    offer_banner_router,
    support_router,
    students_router,
)
from app.routes.study_materials import router as study_materials_router
from app.routes.feature_flags import router as feature_flags_router
from app.routes.app_version import router as app_version_router, version_gate
from app.routes.credits import router as credits_router
from app.routes.purchases import router as purchases_router
from app.routes.subscriptions import router as subscriptions_router, public_router as subscriptions_public_router, portal_router, internal_router as subscriptions_internal_router
from app.routes.performance import router as performance_router
from app.routes.verify import router as verify_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    await connect_to_mongo()
    yield
    await close_mongo_connection()


app = FastAPI(
    title="Education API",
    description="FastAPI CRUD application for education management with MongoDB",
    version="1.0.0",
    lifespan=lifespan,
    swagger_ui_parameters={"persistAuthorization": True},
    # The API description is for development only
    docs_url="/docs" if settings.environment.lower() == "development" else None,
    redoc_url="/redoc" if settings.environment.lower() == "development" else None,
    openapi_url="/openapi.json" if settings.environment.lower() == "development" else None,
)

app.state.limiter = limiter
app.middleware("http")(version_gate)  # 426 for builds below min_supported_version (setting)


@app.exception_handler(RateLimitExceeded)
async def rate_limit_exceeded_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(
        status_code=429,
        content={"data": None, "message": "Too many requests. Please try again later."}
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://localhost:3050",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Mount static files for resources
app.mount("/resources-data", StaticFiles(directory="resources-data"), name="resources")

app.include_router(auth_router, prefix="/api")
app.include_router(courses_router, prefix="/api")
app.include_router(subjects_router, prefix="/api")
app.include_router(chapters_router, prefix="/api")
app.include_router(topics_router, prefix="/api")
app.include_router(study_materials_router, prefix="/api")
app.include_router(public_router, prefix="/api")
app.include_router(public_solutions_router, prefix="/api")
app.include_router(set_tests_router, prefix="/api")
# User Generated Tests (private to each user)
app.include_router(user_tests_router, prefix="/api")
# Predefined Tests (admin creates, all users can take)
app.include_router(predefined_tests_router, prefix="/api")
# Unified Test Attempts (submit any test, view history)
app.include_router(test_attempts_router, prefix="/api")
# Previous-year papers (own collections, own attempts)
app.include_router(pyq_router, prefix="/api")
app.include_router(public_render_router, prefix="/api")
# Daily practice (today's sets, own attempts and streak)
app.include_router(dpp_router, prefix="/api")
# Share messages for a finished attempt
app.include_router(share_router, prefix="/api")
# Feature flags read by the apps
app.include_router(features_router, prefix="/api")
# Per-version / per-user feature flags (apps read /features/me; admin edits)
app.include_router(feature_flags_router, prefix="/api")
app.include_router(app_version_router, prefix="/api")
app.include_router(credits_router, prefix="/api")
app.include_router(purchases_router, prefix="/api")
# Pro subscriptions (flag `subscriptions`): /subscriptions/*, /public/plans, /public/code-check, /portal/register-pro
app.include_router(subscriptions_router, prefix="/api")
app.include_router(subscriptions_public_router, prefix="/api")
app.include_router(portal_router, prefix="/api")
app.include_router(subscriptions_internal_router, prefix="/api")
app.include_router(performance_router, prefix="/api")
# Exam Configurations (admin manages exam data for rank prediction)
app.include_router(exam_configs_router, prefix="/api")
app.include_router(global_notifications_router, prefix="/api")
# Activity logs (app usage events, pre-login activity linked to the user at login)
app.include_router(activity_logs_router, prefix="/api")
# Question reports (students report a question from review; admins triage)
app.include_router(question_reports_router, prefix="/api")
app.include_router(offer_banner_router, prefix="/api")
app.include_router(support_router, prefix="/api")
app.include_router(verify_router, prefix="/api")
app.include_router(students_router, prefix="/api")


@app.get("/")
async def root():
    return {"message": "Education API is running"}


@app.get("/health")
async def health_check():
    return {"status": "healthy"}
