"""Today's admin actions, served by the admin app for whichever app is picked.

The route modules here are admin-owned copies of the ones in app/routes. They are mounted under
/api/manage/{app}/api/..., so the pages that already call /api/... only need another base address.
"""
from datetime import datetime

from fastapi import APIRouter, Depends, Request

from app.admin.auth import audit, require_admin_session
from app.admin.db import APPS, app_db, use_for_editing
from app.admin.manage import (activity_logs, admin_predefined_tests, admin_users, chapters, courses, offer_banner,
                              question_reports, set_tests, subjects, support_tickets, topics)
from app.admin.safe import clean

# which collection the id in a changing request belongs to, to record the old and new value
_TARGETS = {"admin/users": ("users", "user_id"), "admin/predefined-tests": ("predefined_tests", "test_id"),
            "set-tests": ("set_tests", "set_test_id"), "admin/support": ("support_tickets", "ticket_id"),
            "admin/question-reports": ("question_reports", "question_id"), "admin/offer-banner": ("offer_banner", None)}


async def _document(app: str, request: Request):
    path = request.url.path.split(f"/manage/{app}/api/", 1)[-1]
    for prefix, (collection, param) in _TARGETS.items():
        if path.startswith(prefix):
            db = app_db(app)
            if param is None:
                return clean(await db[collection].find_one({}))
            value = request.path_params.get(param)
            if not value:
                return None
            key = "question_id" if collection == "question_reports" else "id"
            return clean(await db[collection].find_one({key: value}, {"questions": 0}))
    return None


async def bind_app(app: str, request: Request, session: dict = Depends(require_admin_session)):
    """Point the copied routes at the picked app and record every change."""
    use_for_editing(app)
    if request.method == "GET":
        yield
        return
    before = await _document(app, request)
    detail = {"app": APPS[app][0], "method": request.method, "path": request.url.path, "query": clean(dict(request.query_params))}
    try:
        detail["body"] = clean(await request.json())
    except ValueError:
        pass
    try:
        yield
    except Exception as error:
        await audit("change_failed", session["admin_id"], request, error=str(error)[:300], **detail)
        raise
    await audit("change", session["admin_id"], request, before=before, after=await _document(app, request),
                finished_at=datetime.utcnow().isoformat() + "Z", **detail)


router = APIRouter(prefix="/manage/{app}/api", dependencies=[Depends(bind_app)])
for one in (admin_users.router, admin_predefined_tests.router, set_tests.router, offer_banner.admin_router,
            support_tickets.admin_router, question_reports.admin_router, activity_logs.admin_router,
            courses.router, subjects.router, chapters.router, topics.router):
    router.include_router(one)
