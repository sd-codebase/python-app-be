from app.routes.courses import router as courses_router
from app.routes.subjects import router as subjects_router
from app.routes.chapters import router as chapters_router
from app.routes.topics import router as topics_router
from app.routes.auth import router as auth_router
from app.routes.tests import router as user_tests_router
from app.routes.set_tests import router as set_tests_router
from app.routes.predefined_tests import router as predefined_tests_router
from app.routes.test_attempts import router as test_attempts_router
from app.routes.public import router as public_router, solutions_router as public_solutions_router, render_router as public_render_router
from app.routes.pyq import router as pyq_router
from app.routes.dpp import router as dpp_router
from app.routes.share import router as share_router
from app.routes.features import router as features_router
from app.routes.exam_configs import router as exam_configs_router
from app.routes.global_notifications import router as global_notifications_router
from app.routes.activity_logs import router as activity_logs_router
from app.routes.question_reports import router as question_reports_router
from app.routes.offer_banner import router as offer_banner_router
from app.routes.support_tickets import router as support_router
from app.routes.students import router as students_router

__all__ = [
    "courses_router",
    "subjects_router",
    "chapters_router",
    "topics_router",
    "auth_router",
    "user_tests_router",
    "set_tests_router",
    "predefined_tests_router",
    "test_attempts_router",
    "public_router",
    "public_render_router",
    "public_solutions_router",
    "pyq_router",
    "dpp_router",
    "features_router",
    "share_router",
    "exam_configs_router",
    "global_notifications_router",
    "activity_logs_router",
    "question_reports_router",
    "offer_banner_router",
    "support_router",
    "students_router",
]
