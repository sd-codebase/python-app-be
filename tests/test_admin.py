import asyncio
import os
from datetime import datetime

import pytest

os.environ.setdefault("ADMIN_MONGODB_URL", "mongodb://localhost:1")
os.environ.setdefault("ADMIN_JWT_SECRET", "test-secret")

from fastapi.testclient import TestClient  # noqa: E402

from app.admin.auth import next_ist_midnight  # noqa: E402
from app.admin.safe import clean  # noqa: E402
from app.admin_main import app  # noqa: E402


@pytest.mark.parametrize("now, end", [
    (datetime(2026, 12, 22, 18, 31), datetime(2026, 12, 23, 18, 30)),  # 00:01 IST: almost 24 hours
    (datetime(2026, 12, 22, 17, 30), datetime(2026, 12, 22, 18, 30)),  # 23:00 IST: one hour
])
def test_sessions_end_at_midnight_in_india(now, end):
    assert next_ist_midnight(now) == end


def test_secrets_never_leave_and_phones_are_masked():
    out = clean({"password_hash": "x", "otp_code": "1", "token": "t", "props": {"accessToken": "a", "phone": "9876543210"}})
    assert out == {"props": {"phone": "98•••••210"}}


def test_every_data_route_needs_an_admin_sign_in():
    client = TestClient(app)
    public = {"/api/admin-auth/send-otp", "/api/admin-auth/verify-otp"}
    for route in app.routes:
        if route.path in public:
            continue
        path = route.path.replace("{app}", "neet").replace("{name}", "users").replace("{question_id}", "q")
        for method in route.methods:
            assert client.request(method, path).status_code in (401, 403), (method, path)


def test_no_registration_and_no_student_routes():
    paths = {r.path for r in app.routes}
    assert not any(w in p for p in paths for w in ("register", "signup", "migrate", "docs", "openapi"))


def test_student_app_does_not_load_admin_dashboard_routes():
    from app.main import app as students

    assert not any("admin-auth" in r.path or r.path.startswith("/api/apps") for r in students.routes)
