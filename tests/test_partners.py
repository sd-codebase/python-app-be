"""Partners service against an in-memory Mongo (mongomock-motor), through the real FastAPI app."""
import asyncio
import re

import httpx
import pytest

mongomock_motor = pytest.importorskip("mongomock_motor")

from app.partners import db as pdb  # noqa: E402
from app.partners import limits, manage, portal, rules  # noqa: E402
from app.partners.config import settings  # noqa: E402
from app.partners.prices import APPS, TIER_PLANS  # noqa: E402
from app.partners_main import app  # noqa: E402

KEY = {"X-Internal-Key": "int-key"}


@pytest.fixture
def env(monkeypatch, capsys):
    db = mongomock_motor.AsyncMongoMockClient()["partners_test"]
    monkeypatch.setattr(pdb, "database", lambda: db)
    monkeypatch.setattr(settings, "partners_jwt_secret", "test-secret")
    monkeypatch.setattr(settings, "partners_internal_key", "int-key")
    monkeypatch.setattr(settings, "notification_mode", "development")
    import app.config as base
    monkeypatch.setattr(base.settings, "notification_mode", "development")
    limits.reset_all()
    asyncio.run(pdb.ensure_indexes(db))
    return db


def run(coro):
    return asyncio.run(coro)


def last_otp(capsys) -> str:
    return re.findall(r"\[WHATSAPP\] OTP: (\d{6})", capsys.readouterr().out)[-1]


async def call(method, path, token=None, headers=None, **kw):
    h = dict(headers or {})
    if token:
        h["Authorization"] = f"Bearer {token}"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        return await c.request(method, "/api" + path, headers=h, **kw)


def api(method, path, token=None, headers=None, **kw):
    return run(call(method, path, token, headers, **kw))


def signup(capsys, phone="9876500001", name="Rahul Sharma", db=None):
    r = api("POST", "/auth/register", json={"name": name, "phone": phone, "email": "r@example.com"})
    assert r.status_code == 200, r.text
    r = api("POST", "/auth/verify-otp", json={"phone": phone, "otp": last_otp(capsys)})
    assert r.status_code == 200, r.text
    return r.json()


def premium(db, partner_id):
    run(manage.set_premium(db, partner_id, True, "admin1"))


# ---- auth ----

def test_register_then_login(env, capsys):
    out = signup(capsys)
    assert out["partner"]["type"] == "partner" and out["partner"]["status"] == "on"
    assert out["partner"]["premium_status"] == "none" and out["access_token"]
    me = api("GET", "/me", out["access_token"]).json()
    assert me["partner"]["name"] == "Rahul Sharma" and me["totals"]["earned"] == 0

    assert api("POST", "/auth/register", json={"name": "X Y", "phone": "9876500001", "email": "a@b.co"}).json()["detail"]["code"] == "phone_registered"
    run(env.otp.update_one({"phone": "9876500001"}, {"$set": {"sent_at": None}}))
    assert api("POST", "/auth/send-otp", json={"phone": "9876500001"}).status_code == 200
    r = api("POST", "/auth/verify-otp", json={"phone": "9876500001", "otp": last_otp(capsys)})
    assert r.status_code == 200 and r.json()["partner"]["id"] == out["partner"]["id"]
    assert run(env.partners.count_documents({})) == 1


def test_login_unknown_number_and_unverified_signup_makes_no_partner(env, capsys):
    assert api("POST", "/auth/send-otp", json={"phone": "9000000000"}).json()["detail"]["code"] == "not_registered"
    api("POST", "/auth/register", json={"name": "Asha", "phone": "9000000001", "email": "a@b.co"})
    assert run(env.partners.count_documents({})) == 0


def test_wrong_otp_locks_and_otp_is_single_use(env, capsys):
    api("POST", "/auth/register", json={"name": "Asha", "phone": "9000000002", "email": "a@b.co"})
    good = last_otp(capsys)
    bad = "000000" if good != "000000" else "111111"
    for _ in range(5):
        assert api("POST", "/auth/verify-otp", json={"phone": "9000000002", "otp": bad}).status_code == 401
    r = api("POST", "/auth/verify-otp", json={"phone": "9000000002", "otp": good})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "locked"


def test_otp_resend_wait_and_rate_limit(env, capsys):
    api("POST", "/auth/register", json={"name": "Asha", "phone": "9000000003", "email": "a@b.co"})
    assert api("POST", "/auth/register", json={"name": "Asha", "phone": "9000000003", "email": "a@b.co"}).json()["detail"]["code"] == "wait"
    limits.otp_per_phone.limit = 1
    try:
        run(env.otp.update_one({"phone": "9000000003"}, {"$set": {"sent_at": None}}))
        assert api("POST", "/auth/register", json={"name": "Asha", "phone": "9000000003", "email": "a@b.co"}).json()["detail"]["code"] == "too_many"
    finally:
        limits.otp_per_phone.limit = 5


def test_partner_routes_need_sign_in_and_internal_needs_key(env):
    for m, p in (("GET", "/me"), ("GET", "/codes"), ("POST", "/codes"), ("GET", "/sales"), ("GET", "/seats"),
                 ("POST", "/seats/register"), ("POST", "/premium/request"), ("GET", "/codes/suggest")):
        assert api(m, p).status_code == 401, p
    assert api("POST", "/internal/codes/check", json={"code": "ABCD", "app_for": "neet"}).status_code == 401
    assert api("POST", "/internal/sales", headers={"X-Internal-Key": "nope"}, json={}).status_code == 401


def test_switched_off_partner_is_signed_out(env, capsys):
    out = signup(capsys)
    run(manage.set_partner_status(env, out["partner"]["id"], False))
    assert api("GET", "/me", out["access_token"]).status_code == 401


# ---- codes ----

def test_code_create_uniqueness_rules_and_toggle(env, capsys):
    a = signup(capsys)["access_token"]
    b = signup(capsys, phone="9876500002", name="Priya")["access_token"]
    r = api("POST", "/codes", a, json={"code": "rahul", "period": "y1"})
    assert r.status_code == 200 and r.json()["code"]["code"] == "RAHUL" and r.json()["code"]["status"] == "on"
    assert api("POST", "/codes", b, json={"code": "Rahul", "period": "m6"}).json()["detail"]["code"] == "code_taken"
    assert api("POST", "/codes", a, json={"code": "RA-HUL", "period": "y1"}).json()["detail"]["code"] == "bad_code"
    assert api("POST", "/codes", a, json={"code": "ABC", "period": "y1"}).status_code == 422
    assert api("POST", "/codes", a, json={"code": "ABCD", "period": "m1"}).status_code == 422
    codes = api("GET", "/codes", a).json()["codes"]
    assert [c["code"] for c in codes] == ["RAHUL"] and codes[0]["period"] == "y1"

    assert api("POST", "/codes/RAHUL/toggle", b).status_code == 404  # not B's code
    assert api("POST", "/codes/rahul/toggle", a).json()["status"] == "off"
    assert api("POST", "/codes/RAHUL/toggle", a).json()["status"] == "on"
    run(manage.set_code_status(env, "RAHUL", False))
    assert api("POST", "/codes/RAHUL/toggle", a).json()["detail"]["code"] == "code_off_by_admin"


def test_code_suggestions_skip_taken_names(env, capsys):
    a = signup(capsys)["access_token"]
    api("POST", "/codes", a, json={"code": "RAHUL", "period": "y1"})
    s = api("GET", "/codes/suggest", a).json()["suggestions"]
    assert len(s) == 5 and "RAHUL" not in s and s[0] == "RAHULNEET"
    assert all(rules.valid_code(c) for c in s)
    s = api("GET", "/codes/suggest", a, params={"base": "Om"}).json()["suggestions"]
    assert all(rules.valid_code(c) for c in s) and "OMNEET" in s


# ---- internal: code check + sales ----

def make_code(capsys, code="RAHUL", period="y1"):
    out = signup(capsys)
    api("POST", "/codes", out["access_token"], json={"code": code, "period": period})
    return out


@pytest.mark.parametrize("app_for, period, price, sell, earn", [
    ("neet", "y1", 1199, 1499, 300), ("mht-cet-pcb", "m6", 749, 949, 150),
    ("mpsc-gs", "y1", 799, 999, 190), ("mpsc-gs", "m6", 549, 649, 115),
    ("police-bharti", "y1", 399, 499, 75), ("school-1-8", "m6", 299, 349, 75),
])
def test_code_check_uses_the_apps_tier(env, capsys, app_for, period, price, sell, earn):
    out = make_code(capsys, period=period)
    r = api("POST", "/internal/codes/check", headers=KEY, json={"code": "rahul", "app_for": app_for}).json()
    assert r == {"valid": True, "code": "RAHUL", "plan_id": period, "days": 365 if period == "y1" else 182,
                 "show": r["show"], "price": price, "sell": sell, "earn": earn, "partner_id": out["partner"]["id"]}


def test_code_check_uses_plans_sent_by_the_app(env, capsys):
    make_code(capsys)
    plans = [dict(p) for p in TIER_PLANS["A"]]
    plans[3]["code"] = 1099
    r = api("POST", "/internal/codes/check", headers=KEY, json={"code": "RAHUL", "app_for": "neet", "plans": plans}).json()
    assert r["price"] == 1099


def test_code_check_invalid_off_and_too_many(env, capsys):
    out = make_code(capsys)
    chk = lambda c, **k: api("POST", "/internal/codes/check", headers=KEY, json={"code": c, "app_for": "neet", **k}).json()  # noqa: E731
    assert chk("NOPE") == {"valid": False, "reason": "invalid"}
    assert chk("a b") == {"valid": False, "reason": "invalid"}
    api("POST", "/codes/RAHUL/toggle", out["access_token"])
    assert chk("RAHUL") == {"valid": False, "reason": "off"}
    api("POST", "/codes/RAHUL/toggle", out["access_token"])
    run(manage.set_partner_status(env, out["partner"]["id"], False))
    assert chk("RAHUL") == {"valid": False, "reason": "off"}
    run(manage.set_partner_status(env, out["partner"]["id"], True))
    assert chk("RAHUL")["valid"] is True
    limits.reset_all()
    for _ in range(10):
        chk("NOPE", client_ip="5.5.5.5")
    assert chk("RAHUL", client_ip="5.5.5.5") == {"valid": False, "reason": "too_many"}
    assert chk("RAHUL", client_ip="6.6.6.6")["valid"] is True
    assert api("POST", "/internal/codes/check", headers=KEY, json={"code": "RAHUL", "app_for": "xyz"}).status_code == 400


def test_sales_are_recorded_once_per_payment(env, capsys):
    out = make_code(capsys)
    sale = {"payment_id": "pay_1", "app_for": "neet", "plan_id": "y1", "code": "RAHUL", "price": 1199}
    a = api("POST", "/internal/sales", headers=KEY, json=sale).json()
    b = api("POST", "/internal/sales", headers=KEY, json=sale).json()  # retry / webhook
    assert a == {"recorded": True, "duplicate": False, "earn": 300, "partner_id": out["partner"]["id"]}
    assert b["duplicate"] is True and b["earn"] == 300
    api("POST", "/internal/sales", headers=KEY, json={**sale, "payment_id": "pay_2", "app_for": "mpsc-gs", "price": 799})
    s = api("GET", "/sales", out["access_token"]).json()
    assert s["totals"] == {"sales": 2, "earned": 490, "settled": 0, "unsettled": 490}
    assert all("student_phone" not in x and "phone" not in x for x in s["sales"])
    assert api("GET", "/codes", out["access_token"]).json()["codes"][0]["sales"] == 2
    assert api("POST", "/internal/sales", headers=KEY, json={**sale, "payment_id": "pay_3", "code": "NONE"}).status_code == 404

    r = run(manage.mark_sales_settled(env, out["partner"]["id"], ["pay_1"]))
    assert r == {"settled": 1, "amount": 300}
    assert run(manage.mark_sales_settled(env, out["partner"]["id"])) == {"settled": 1, "amount": 190}
    assert api("GET", "/sales", out["access_token"]).json()["totals"]["unsettled"] == 0


# ---- Premium + seats ----

def test_premium_request_and_gating(env, capsys):
    out = signup(capsys)
    t, pid = out["access_token"], out["partner"]["id"]
    assert api("GET", "/seats", t).json()["detail"]["code"] == "premium_required"
    assert api("POST", "/seats/register", t, json={"seat_id": "NEET-AAAA-BBBB", "name": "Stu", "phone": "9123456780"}).status_code == 403
    assert api("POST", "/premium/request", t).json() == {"premium_status": "requested"}
    assert api("GET", "/me", t).json()["partner"]["premium_status"] == "requested"
    with pytest.raises(manage.ManageError):
        run(manage.create_seat_batch(env, pid, "neet", "y1", 2))  # not approved yet
    premium(env, pid)
    assert api("GET", "/seats", t).status_code == 200
    assert api("POST", "/premium/request", t).json() == {"premium_status": "approved"}


def test_seat_batch_create_and_cancel(env, capsys):
    out = signup(capsys)
    pid = out["partner"]["id"]
    premium(env, pid)
    b = run(manage.create_seat_batch(env, pid, "mpsc-gs", "m6", 5, amount=1995, payment_ref="UPI123", admin_id="a1"))
    assert len(set(b["seat_ids"])) == 5 and all(re.match(r"^MPSC-[A-HJKMNP-Z2-9]{4}-[A-HJKMNP-Z2-9]{4}$", s) for s in b["seat_ids"])
    assert run(env.seat_batches.find_one({"id": b["id"]}))["amount"] == 1995
    seats = api("GET", "/seats", out["access_token"]).json()
    assert seats["summary"] == [{"app_for": "mpsc-gs", "plan_id": "m6", "unused": 5, "used": 0, "cancelled": 0}]
    run(manage.cancel_seat(env, b["seat_ids"][0].lower()))
    with pytest.raises(manage.ManageError) as e:
        run(manage.cancel_seat(env, b["seat_ids"][0]))
    assert e.value.code == "seat_not_unused"
    for bad in (("neet", "m1", 1), ("neet", "y1", 0), ("xyz", "y1", 1)):
        with pytest.raises(manage.ManageError):
            run(manage.create_seat_batch(env, pid, *bad))
    assert api("GET", "/seats", out["access_token"], params={"status": "cancelled"}).json()["seats"][0]["id"] == b["seat_ids"][0]


def test_seat_ids_use_each_apps_prefix():
    for app_for, (_, prefix) in APPS.items():
        assert rules.new_seat_id(app_for).startswith(prefix + "-")
        assert rules.SEAT_RE.match(rules.new_seat_id(app_for))


def test_seat_register_success_409_and_seat_stays_unused(env, capsys, monkeypatch):
    out = signup(capsys)
    t, pid = out["access_token"], out["partner"]["id"]
    premium(env, pid)
    seat_a, seat_b = run(manage.create_seat_batch(env, pid, "neet", "y1", 2))["seat_ids"]
    calls = []
    existing = {"9123456780"}

    async def fake(app_for, body):
        calls.append((app_for, body))
        if body["phone"] in existing and not body["confirm_existing"]:
            return 409, {"detail": {"code": "already_registered", "pro": True, "pro_until": "2027-03-01T00:00:00Z"}}
        was = body["phone"] in existing
        existing.add(body["phone"])
        return 200, {"existing": was, "pro_until": "2028-03-01T00:00:00Z" if was else "2028-01-01T00:00:00Z"}

    monkeypatch.setattr(portal, "register_pro_on_app", fake)
    r = api("POST", "/seats/register", t, json={"seat_id": seat_a, "name": "Old User", "phone": "9123456780"})
    d = r.json()["detail"]
    assert r.status_code == 409 and d["code"] == "already_registered"
    assert d["pro"] is True and d["pro_until"] == "2027-03-01T00:00:00Z"  # the warning the portal shows
    assert run(env.seats.find_one({"id": seat_a}))["status"] == "unused"

    r = api("POST", "/seats/register", t, json={"seat_id": seat_a.lower(), "name": "New Student", "phone": "9123456781"})
    assert r.status_code == 200 and r.json()["status"] == "used"
    assert r.json()["existing"] is False
    assert calls[-1] == ("neet", {"name": "New Student", "phone": "9123456781", "plan_id": "y1", "seat_id": seat_a,
                                  "confirm_existing": False})
    s = run(env.seats.find_one({"id": seat_a}))
    assert s["status"] == "used" and s["student_phone"] == "9123456781" and s["used_at"] and s["existing"] is False

    r = api("POST", "/seats/register", t, json={"seat_id": seat_a, "name": "Again", "phone": "9123456782"})
    assert r.json()["detail"]["code"] == "seat_not_unused"

    async def down(app_for, body):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(portal, "register_pro_on_app", down)
    r = api("POST", "/seats/register", t, json={"seat_id": seat_b, "name": "Stu", "phone": "9123456783"})
    assert r.status_code == 502 and run(env.seats.find_one({"id": seat_b}))["status"] == "unused"

    other = signup(capsys, phone="9876500009", name="Other")
    assert run(env.seats.find_one({"id": seat_b}))["status"] == "unused"
    premium(env, other["partner"]["id"])
    r = api("POST", "/seats/register", other["access_token"], json={"seat_id": seat_b, "name": "Stu", "phone": "9123456783"})
    assert r.json()["detail"]["code"] == "seat_not_found"


def test_register_pro_call_sends_portal_key(monkeypatch):
    seen = {}

    def handler(request):
        seen["url"], seen["key"] = str(request.url), request.headers.get("x-portal-key")
        return httpx.Response(409, json={"detail": {"code": "already_registered"}})

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw))
    monkeypatch.setattr(settings, "app_backends", {"neet": {"url": "http://127.0.0.1:8051/", "portal_key": "pk"}})
    status, body = run(portal.register_pro_on_app("neet", {"phone": "9"}))
    assert (status, seen["url"], seen["key"]) == (409, "http://127.0.0.1:8051/api/portal/register-pro", "pk")
    assert portal._is_already_registered(status, body)
    assert run(portal.register_pro_on_app("jee-mains", {})) == (503, {"code": "backend_not_set_up"})


def test_student_app_does_not_load_partner_routes():
    from app.main import app as students

    assert not any(r.path.startswith("/api/internal/codes") or r.path.startswith("/api/seats") for r in students.routes)


def test_seat_register_existing_user_warn_then_confirm(env, capsys, monkeypatch):
    out = signup(capsys)
    t, pid = out["access_token"], out["partner"]["id"]
    premium(env, pid)
    seat = run(manage.create_seat_batch(env, pid, "jee-mains", "m6", 1))["seat_ids"][0]
    sent = []

    async def fake(app_for, body):
        sent.append(body["confirm_existing"])
        if not body["confirm_existing"]:
            return 409, {"detail": {"code": "already_registered", "pro": False, "pro_until": None}}
        return 200, {"existing": True, "pro_until": "2027-07-02T00:00:00Z"}

    monkeypatch.setattr(portal, "register_pro_on_app", fake)
    body = {"seat_id": seat, "name": "Existing", "phone": "9123400000"}
    r = api("POST", "/seats/register", t, json=body)
    assert r.status_code == 409 and r.json()["detail"]["pro"] is False and r.json()["detail"]["pro_until"] is None
    assert run(env.seats.find_one({"id": seat}))["status"] == "unused"
    r = api("POST", "/seats/register", t, json={**body, "confirm_existing": True})
    assert r.status_code == 200 and r.json()["existing"] is True and r.json()["pro_until"] == "2027-07-02T00:00:00Z"
    assert sent == [False, True]
    s = run(env.seats.find_one({"id": seat}))
    assert s["status"] == "used" and s["existing"] is True
    assert api("GET", "/seats", t).json()["seats"][0]["existing"] is True
