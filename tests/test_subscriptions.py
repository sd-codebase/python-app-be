"""Subscriptions (flag `subscriptions`): plans per tier, Pro math, trial, gating, code check, web order/confirm, Play, Portal API."""
import asyncio
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from mongomock_motor import AsyncMongoMockClient
from starlette.requests import Request

from app.config import settings
from app.dependencies import get_current_active_user
from app.routes import auth as A
from app.routes import credits as C
from app.routes import feature_flags as F
from app.routes import subscriptions as R
from app.utils import purchases as pu
from app.utils import store_verify as sv
from app.utils import sub_plans as sp
from app.utils import subscriptions as su
from app.utils.rate_limiter import limiter

def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)

NOW = datetime.utcnow


def make_user(uid="u1", phone="9876543210", **extra):
    d = {"id": uid, "full_name": "Student", "email": f"wa_{phone}@whatsapp.local", "role": "user", "user_type": "regular", "plan": "Free",
         "is_active": True, "is_verified": True, "whatsapp_number": phone, "country_code": "91",
         "created_at": datetime(2026, 1, 1), "updated_at": datetime(2026, 1, 1)}
    d.update(extra)
    return d


class Env:
    def __init__(self, monkeypatch):
        self.db = AsyncMongoMockClient()["subs_test"]
        self.user_id = "u1"
        su._indexed_dbs.clear()
        R._code_hits.clear()
        limiter.enabled = False
        for mod in (R, A, F):
            monkeypatch.setattr(mod, "get_database", lambda: self.db)
        monkeypatch.setattr(settings, "app_for", "neet")
        monkeypatch.setattr(settings, "portal_api_key", "portal-test-key")
        monkeypatch.setattr(settings, "partners_api_url", "")
        app = FastAPI()
        app.state.limiter = limiter
        for r in (R.router, R.public_router, R.portal_router, A.router, F.router):
            app.include_router(r, prefix="/api")

        async def current():
            return await self.db.users.find_one({"id": self.user_id}, {"_id": 0})
        app.dependency_overrides[get_current_active_user] = current
        self.client = TestClient(app)

    def add_user(self, **kw):
        u = make_user(**kw)
        run(self.db.users.insert_one(dict(u)))
        return u

    def flag(self, on=True):
        run(self.db.feature_flags.update_one({"key": "subscriptions"}, {"$set": {"key": "subscriptions", "enabled": on}}, upsert=True))
        run(self.db.feature_flags.update_one({"key": "payments"}, {"$set": {"key": "payments", "enabled": on}}, upsert=True))

    def setting(self, key, typ, value):
        run(self.db.feature_flags.insert_one({"key": key, "type": typ, "value": value}))

    def user(self, uid="u1"):
        return run(self.db.users.find_one({"id": uid}, {"_id": 0}))


@pytest.fixture
def env(monkeypatch):
    e = Env(monkeypatch)
    yield e
    limiter.enabled = True


def req():
    return Request({"type": "http", "method": "GET", "headers": [], "query_string": b"", "path": "/", "client": ("1.1.1.1", 1)})


# ---- plans per tier ------------------------------------------------------------------------------------------------
def test_plan_defaults_per_tier():
    assert [sp.tier_for(a) for a in ("jee-mains", "neet", "jee-advanced", "mht-cet-pcm", "mht-cet-pcb")] == ["A"] * 5
    assert sp.tier_for("mpsc-gs") == "B"
    assert [sp.tier_for(a) for a in ("police-bharti", "scholarship-4", "scholarship-7", "school-1-8")] == ["C"] * 4
    a = {p["id"]: p for p in sp.default_plans("neet")}
    assert (a["m1"]["show"], a["m1"]["sell"], a["m3"]["sell"]) == (399, 249, 599)
    assert (a["m6"]["sell"], a["m6"]["code"], a["m6"]["premium"], a["m6"]["earn"]) == (949, 749, 549, 150)
    assert (a["y1"]["days"], a["y1"]["sell"], a["y1"]["code"], a["y1"]["premium"], a["y1"]["earn"]) == (365, 1499, 1199, 799, 300)
    b = {p["id"]: p for p in sp.default_plans("mpsc-gs")}
    assert (b["m1"]["sell"], b["m3"]["sell"], b["m6"]["code"], b["m6"]["earn"], b["y1"]["code"], b["y1"]["earn"]) == (149, 399, 549, 115, 799, 190)
    c = {p["id"]: p for p in sp.default_plans("police-bharti")}
    assert (c["m1"]["sell"], c["m6"]["sell"], c["m6"]["premium"], c["y1"]["sell"], c["y1"]["code"], c["y1"]["earn"]) == (99, 349, 199, 499, 399, 75)
    assert "code" not in a["m1"] and "code" not in a["m3"]


def test_merge_plans_overrides_and_ignores_bad_values():
    plans = sp.merge_plans([{"id": "m1", "sell": 199}, {"id": "y1", "sell": 0, "code": "x"}, {"id": "zz", "sell": 1}, {"id": "m3", "code": 10}], "neet")
    by = {p["id"]: p for p in plans}
    assert [p["id"] for p in plans] == ["m1", "m3", "m6", "y1"]
    assert by["m1"]["sell"] == 199 and by["y1"]["sell"] == 1499 and by["y1"]["code"] == 1199 and "code" not in by["m3"]
    assert sp.merge_plans("broken", "mpsc-gs")[0]["sell"] == 149


def test_early_bird_prices_and_products():
    y1 = sp.plan_by_id(sp.default_plans("neet"), "y1")
    assert sp.sell_price(y1, True) == 1199 and sp.sell_price(y1, False) == 1499
    assert sp.product_id(y1, True) == "pro_1y_early" and sp.product_id(y1, False) == "pro_1y"
    assert sp.plan_for_product("pro_1y_early") == "y1" and sp.plan_for_product("pro_3m") == "m3" and sp.plan_for_product("credits") is None
    assert sp.early_bird_active((NOW() + timedelta(days=1)).isoformat() + "Z") and not sp.early_bird_active("2020-01-01T00:00:00Z")
    assert not sp.early_bird_active("") and not sp.early_bird_active("not a date")


# ---- Pro math ------------------------------------------------------------------------------------------------------
def test_grant_extends_from_max_now_and_pro_until(env):
    env.add_user()
    r1 = run(su.grant(env.db, "u1", "m1", 30, "web", txn_id="pay_1", amount=249))
    assert abs((r1["pro_until"] - (NOW() + timedelta(days=30))).total_seconds()) < 5
    r2 = run(su.grant(env.db, "u1", "m3", 91, "web", txn_id="pay_2"))
    assert r2["pro_until"] == r1["pro_until"] + timedelta(days=91)
    assert r2["start"] == r1["pro_until"]
    # expired Pro: counts from now, not from the old end
    run(env.db.users.update_one({"id": "u1"}, {"$set": {"pro_until": NOW() - timedelta(days=100)}}))
    r3 = run(su.grant(env.db, "u1", "m1", 30, "web", txn_id="pay_3"))
    assert abs((r3["pro_until"] - (NOW() + timedelta(days=30))).total_seconds()) < 5


def test_grant_is_idempotent_and_refuses_other_user(env):
    env.add_user()
    env.add_user(uid="u2", phone="9876543211")
    first = run(su.grant(env.db, "u1", "m1", 30, "play", txn_id="GPA.1"))
    again = run(su.grant(env.db, "u1", "m1", 30, "play", txn_id="GPA.1"))
    assert again["already"] and again["pro_until"] == first["pro_until"]
    with pytest.raises(su.GrantError) as e:
        run(su.grant(env.db, "u2", "m1", 30, "play", txn_id="GPA.1"))
    assert e.value.code == "already_used"
    assert run(env.db.subscriptions.count_documents({})) == 1


def test_grant_heals_a_pending_record_without_double_days(env):
    env.add_user()
    r = run(su.grant(env.db, "u1", "m1", 30, "web", txn_id="pay_x"))
    run(env.db.subscriptions.update_one({"txn_id": "pay_x"}, {"$set": {"status": "pending"}}))  # crash before marking active
    r2 = run(su.grant(env.db, "u1", "m1", 30, "web", txn_id="pay_x"))
    assert r2["pro_until"] == r["pro_until"]


# ---- flag off = as today ---------------------------------------------------------------------------------------------
def test_flag_off_everything_as_before(env):
    env.add_user()
    assert env.client.get("/api/subscriptions/me").json()["data"] == {"enabled": False}
    assert env.client.post("/api/subscriptions/trial/start").status_code == 403
    me = env.client.get("/api/auth/me").json()["data"]
    assert "pro" not in me and "pro_until" not in me
    assert set(me) == {"id", "full_name", "email", "role", "user_type", "plan", "is_active", "is_verified", "created_at", "updated_at", "exam_year",
                       "plan_expiry", "course_name", "ads_disabled", "ads_cooling_period_minutes", "whatsapp_number", "country_code"}
    flags = env.client.get("/api/features/me").json()["data"]
    assert set(flags) == {"flags", "settings"}
    run(su.require_pro(env.db, env.user(), req()))  # no raise


def test_subscriptions_on_but_payments_off_keeps_current_flow(env):
    """Owner rule: until the payments switch is on, nothing changes even if `subscriptions` is on."""
    env.add_user()
    env.flag()
    run(env.db.feature_flags.update_one({"key": "payments"}, {"$set": {"enabled": False}}))
    assert env.client.get("/api/subscriptions/me").json()["data"] == {"enabled": False}
    me = env.client.get("/api/auth/me").json()["data"]
    assert "pro" not in me
    run(su.require_pro(env.db, env.user(), req()))  # no raise: tests and reviews stay open


def test_flag_on_auth_and_features_me_carry_pro(env):
    env.add_user(pro_until=NOW() + timedelta(days=3))
    env.flag()
    me = env.client.get("/api/auth/me").json()["data"]
    assert me["pro"] is True and me["pro_until"].endswith("Z")
    assert env.client.get("/api/features/me").json()["data"]["pro"] is True


def test_gating_on(env):
    env.add_user()
    env.flag()
    with pytest.raises(HTTPException) as e:
        run(su.require_pro(env.db, env.user(), req()))
    assert e.value.status_code == 403 and e.value.detail["code"] == "pro_required"
    run(env.db.users.update_one({"id": "u1"}, {"$set": {"pro_until": NOW() + timedelta(days=1)}}))
    run(su.require_pro(env.db, env.user(), req()))
    run(env.db.users.update_one({"id": "u1"}, {"$set": {"pro_until": NOW() - timedelta(seconds=1)}}))
    with pytest.raises(HTTPException):
        run(su.require_pro(env.db, env.user(), req()))


def test_credits_not_charged_when_subscriptions_on(env, monkeypatch):
    env.add_user()
    run(env.db.feature_flags.insert_one({"key": "credits", "enabled": True}))
    monkeypatch.setattr(C, "get_database", lambda: env.db)
    assert run(C.credits_on(env.db, env.user(), req())) is True
    env.flag()
    assert run(C.credits_on(env.db, env.user(), req())) is False
    assert run(C.charge_generation(env.db, env.user(), req(), "chapter", "t1")) == 0


# ---- /subscriptions/me, trial, offer -----------------------------------------------------------------------------
def test_me_shape_and_offer(env):
    env.add_user()
    env.flag()
    d = env.client.get("/api/subscriptions/me").json()["data"]
    assert d["enabled"] and not d["pro"] and d["pro_until"] is None and d["source"] is None
    assert d["trial"] == {"available": True, "days": 5} and d["offer_card"] == {"show": True}
    assert d["early_bird"] == {"active": False, "until": None, "y1_price": 1499}
    assert d["plans"][0] == {"id": "m1", "days": 30, "show": 399, "sell": 249, "per_month": 249, "product_id": "pro_1m"}
    assert d["plans"][3]["per_month"] == 125 and d["history"] == []
    assert env.client.post("/api/subscriptions/offer/dismiss").status_code == 200
    assert env.client.get("/api/subscriptions/me").json()["data"]["offer_card"] == {"show": False}


def test_trial_once_and_early_length(env):
    env.add_user()
    env.flag()
    env.setting("sub_early_bird_until", "string", (NOW() + timedelta(days=5)).isoformat() + "Z")
    r = env.client.post("/api/subscriptions/trial/start")
    assert r.status_code == 200 and r.json()["data"]["days"] == 10
    again = env.client.post("/api/subscriptions/trial/start")
    assert again.status_code == 409 and again.json()["detail"]["code"] == "trial_used"
    d = env.client.get("/api/subscriptions/me").json()["data"]
    assert d["pro"] and d["source"] == "trial" and d["trial"]["available"] is False and d["offer_card"]["show"] is False
    assert d["early_bird"]["active"] and d["early_bird"]["y1_price"] == 1199
    assert d["plans"][3]["sell"] == 1199 and d["plans"][3]["product_id"] == "pro_1y_early"
    assert d["history"][0]["plan_id"] == "trial" and d["history"][0]["source"] == "trial"


# ---- code check ------------------------------------------------------------------------------------------------------
def test_code_check_without_partners_url_is_invalid(env):
    r = env.client.post("/api/public/code-check", json={"code": "RAHUL"}).json()["data"]
    assert r == {"valid": False, "reason": "invalid"}


def test_code_check_paths_with_mocked_partners(env, monkeypatch):
    monkeypatch.setattr(settings, "partners_api_url", "http://partners.test")
    monkeypatch.setattr(settings, "partners_internal_key", "ik")
    seen = []

    def handler(request: httpx.Request):
        import json
        body = json.loads(request.content)
        seen.append((request.url.path, request.headers.get("x-internal-key"), body))
        if body["code"] == "RAHUL":
            return httpx.Response(200, json={"valid": True, "code": "RAHUL", "plan_id": "y1", "days": 365, "show": 2499, "price": 1199, "sell": 1499,
                                             "earn": 300, "partner_id": "p1"})
        if body["code"] == "OFFCODE":
            return httpx.Response(200, json={"valid": False, "reason": "off"})
        return httpx.Response(500)

    real = httpx.AsyncClient
    monkeypatch.setattr(su.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), timeout=kw.get("timeout")))
    ok = env.client.post("/api/public/code-check", json={"code": " rahul "}, headers={"x-forwarded-for": "5.6.7.8, 10.0.0.1"}).json()["data"]
    assert ok == {"valid": True, "plan_id": "y1", "price": 1199, "sell": 1499}
    path, key, body = seen[0]
    assert path == "/api/internal/codes/check" and key == "ik" and body["app_for"] == "neet" and body["client_ip"] == "5.6.7.8"
    assert len(body["plans"]) == 4
    assert env.client.post("/api/public/code-check", json={"code": "OFFCODE"}).json()["data"] == {"valid": False, "reason": "off"}
    assert env.client.post("/api/public/code-check", json={"code": "BROKEN"}).json()["data"] == {"valid": False, "reason": "unavailable"}
    assert env.client.post("/api/public/code-check", json={"code": "a!"}).json()["data"] == {"valid": False, "reason": "invalid"}


def test_code_check_rate_limited(env):
    for _ in range(10):
        env.client.post("/api/public/code-check", json={"code": "RAHUL"}, headers={"x-real-ip": "9.9.9.9"})
    r = env.client.post("/api/public/code-check", json={"code": "RAHUL"}, headers={"x-real-ip": "9.9.9.9"}).json()["data"]
    assert r == {"valid": False, "reason": "too_many"}
    assert env.client.post("/api/public/code-check", json={"code": "RAHUL"}, headers={"x-real-ip": "1.2.3.4"}).json()["data"]["reason"] == "invalid"


def test_public_plans(env):
    d = env.client.get("/api/public/plans").json()["data"]
    assert d["enabled"] is False and len(d["plans"]) == 4 and d["early_bird"]["active"] is False


# ---- web order / confirm ---------------------------------------------------------------------------------------
@pytest.fixture
def pay(env, monkeypatch):
    env.add_user()
    env.flag()
    orders, reports = [], []

    async def create(amount, receipt):
        orders.append(amount)
        return {"razorpay_order_id": f"order_{len(orders)}", "amount": amount * 100, "currency": "INR", "key_id": "rzp_test"}

    async def check(code, plans=None, ip=None):
        return {"RAHUL": {"valid": True, "plan_id": "y1", "partner_id": "p1"}, "SIX": {"valid": True, "plan_id": "m6", "partner_id": "p2"}}.get(
            code, {"valid": False, "reason": "invalid"})

    async def report(payment_id, plan_id, code, price, plans=None):
        reports.append((payment_id, plan_id, code, price))
        return True

    monkeypatch.setattr(sv, "create_razorpay_order", create)
    monkeypatch.setattr(su, "partners_check_code", check)
    monkeypatch.setattr(su, "partners_report_sale", report)
    return {"orders": orders, "reports": reports}


def test_web_order_price_selection(env, pay):
    o = env.client.post("/api/subscriptions/web/order", json={"plan_id": "m6"}).json()["data"]
    assert o["price"] == 949 and o["code_applied"] is False and o["razorpay"] == {"key_id": "rzp_test", "order_id": "order_1", "amount": 94900, "currency": "INR"}
    assert o["plan"]["id"] == "m6" and o["merchant_order_id"].startswith("sub_")
    o = env.client.post("/api/subscriptions/web/order", json={"plan_id": "y1", "code": "rahul"}).json()["data"]
    assert o["price"] == 1199 and o["code_applied"] is True
    stored = run(env.db.sub_orders.find_one({"merchant_order_id": o["merchant_order_id"]}))
    assert stored["code"] == "RAHUL" and stored["partner_id"] == "p1" and stored["price"] == 1199 and stored["days"] == 365
    r = env.client.post("/api/subscriptions/web/order", json={"plan_id": "m6", "code": "RAHUL"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "code_plan_mismatch"
    r = env.client.post("/api/subscriptions/web/order", json={"plan_id": "m1", "code": "RAHUL"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "code_not_allowed"
    r = env.client.post("/api/subscriptions/web/order", json={"plan_id": "y1", "code": "NOPE"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "invalid_code"


def test_web_order_early_bird(env, pay):
    env.setting("sub_early_bird_until", "string", (NOW() + timedelta(days=2)).isoformat() + "Z")
    assert env.client.post("/api/subscriptions/web/order", json={"plan_id": "y1"}).json()["data"]["price"] == 1199
    assert env.client.post("/api/subscriptions/web/order", json={"plan_id": "m6"}).json()["data"]["price"] == 949


def test_web_order_flag_off(env, pay):
    env.flag(False)
    assert env.client.post("/api/subscriptions/web/order", json={"plan_id": "m1"}).status_code == 403


def test_confirm_is_idempotent_and_reports_sale_once(env, pay, monkeypatch):
    o = env.client.post("/api/subscriptions/web/order", json={"plan_id": "y1", "code": "RAHUL"}).json()["data"]
    monkeypatch.setattr(sv, "razorpay_checkout_signature_ok", lambda oid, pid, sig: sig == "good-signature")

    async def payment(pid):
        return {"status": "captured", "order_id": o["razorpay"]["order_id"], "amount": 119900, "currency": "INR"}
    monkeypatch.setattr(sv, "razorpay_payment", payment)
    body = {"merchant_order_id": o["merchant_order_id"], "payment_id": "pay_ABC123", "signature": "good-signature"}
    bad = env.client.post("/api/subscriptions/web/confirm-razorpay", json={**body, "signature": "bad-signature"})
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_signature"
    a = env.client.post("/api/subscriptions/web/confirm-razorpay", json=body).json()["data"]
    b = env.client.post("/api/subscriptions/web/confirm-razorpay", json=body).json()["data"]
    assert a["state"] == "COMPLETED" and a["pro_until"] == b["pro_until"]
    # the webhook for the same payment changes nothing either
    assert run(R.settle_from_webhook(env.db, o["razorpay"]["order_id"], "pay_ABC123")) is True
    assert su.iso(env.user()["pro_until"]) == a["pro_until"]
    assert pay["reports"] == [("pay_ABC123", "y1", "RAHUL", 1199)]
    sub = run(env.db.subscriptions.find_one({"txn_id": "pay_ABC123"}))
    assert (sub["source"], sub["amount"], sub["code"], sub["partner_id"], sub["plan_id"]) == ("web", 1199, "RAHUL", "p1", "y1")
    assert run(env.db.subscriptions.count_documents({})) == 1


def test_confirm_refuses_wrong_amount(env, pay, monkeypatch):
    o = env.client.post("/api/subscriptions/web/order", json={"plan_id": "m1"}).json()["data"]
    monkeypatch.setattr(sv, "razorpay_checkout_signature_ok", lambda *a: True)

    async def payment(pid):
        return {"status": "captured", "order_id": o["razorpay"]["order_id"], "amount": 100, "currency": "INR"}
    monkeypatch.setattr(sv, "razorpay_payment", payment)
    r = env.client.post("/api/subscriptions/web/confirm-razorpay", json={"merchant_order_id": o["merchant_order_id"], "payment_id": "pay_LOW1", "signature": "x" * 20})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "amount_mismatch" and "pro_until" not in env.user()


def test_webhook_unknown_order(env):
    assert run(R.settle_from_webhook(env.db, "order_nope", "pay_1")) is False


# ---- Play ----------------------------------------------------------------------------------------------------------------
def test_play_grant_idempotent_and_consumed(env, monkeypatch):
    env.add_user()
    env.add_user(uid="u2", phone="9876543211")
    env.flag()
    consumed = []

    async def verify(product, token):
        return {"txn_id": "GPA.3333-" + token}

    async def consume(product, token):
        consumed.append((product, token))
    monkeypatch.setattr(sv, "verify_google", verify)
    monkeypatch.setattr(sv, "consume_google", consume)
    a = env.client.post("/api/subscriptions/play", json={"product_id": "pro_3m", "token": "tok-123"}).json()["data"]
    b = env.client.post("/api/subscriptions/play", json={"product_id": "pro_3m", "token": "tok-123"}).json()["data"]
    assert a["plan_id"] == "m3" and not a["already"] and b["already"] and a["pro_until"] == b["pro_until"]
    assert consumed == [("pro_3m", "tok-123")] * 2
    sub = run(env.db.subscriptions.find_one({"txn_id": "GPA.3333-tok-123"}))
    assert (sub["source"], sub["amount"], sub["days"]) == ("play", 599, 91)
    env.user_id = "u2"
    r = env.client.post("/api/subscriptions/play", json={"product_id": "pro_3m", "token": "tok-123"})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_used"
    assert env.client.post("/api/subscriptions/play", json={"product_id": "p99", "token": "tok-999"}).status_code == 400


def test_play_not_paid(env, monkeypatch):
    env.add_user()
    env.flag()

    async def verify(product, token):
        raise pu.PurchaseError("not_paid", "pending")
    monkeypatch.setattr(sv, "verify_google", verify)
    r = env.client.post("/api/subscriptions/play", json={"product_id": "pro_1y_early", "token": "tok-123"})
    assert r.status_code == 402 and "pro_until" not in env.user()


# ---- Portal API ------------------------------------------------------------------------------------------------------
K = {"X-Portal-Key": "portal-test-key"}
SEAT = {"name": "Asha Patil", "phone": "9123456780", "plan_id": "y1", "seat_id": "NEET-7KQ4-M9XP"}


def test_portal_requires_key(env, monkeypatch):
    assert env.client.post("/api/portal/register-pro", json=SEAT).status_code == 401
    assert env.client.post("/api/portal/register-pro", json=SEAT, headers={"X-Portal-Key": "wrong"}).status_code == 401
    monkeypatch.setattr(settings, "portal_api_key", "")
    assert env.client.post("/api/portal/register-pro", json=SEAT, headers={"X-Portal-Key": ""}).status_code == 401


def test_portal_new_user_created_like_signup(env):
    r = env.client.post("/api/portal/register-pro", json=SEAT, headers=K)
    assert r.status_code == 200 and r.json()["existing"] is False
    u = run(env.db.users.find_one({"whatsapp_number": "9123456780"}, {"_id": 0}))
    ref = A.new_user_doc("9123456780", NOW())
    assert set(u) - {"pro_until", "sub_applied"} == set(ref)
    assert (u["full_name"], u["is_active"], u["is_verified"], u["email"], u["plan"], u["role"]) == ("Asha Patil", True, True, "wa_9123456780@whatsapp.local", "Free", "user")
    assert abs((u["pro_until"] - (NOW() + timedelta(days=365))).total_seconds()) < 5
    sub = run(env.db.subscriptions.find_one({"txn_id": "NEET-7KQ4-M9XP"}))
    assert sub["source"] == "seat" and sub["user_id"] == u["id"]
    again = env.client.post("/api/portal/register-pro", json=SEAT, headers=K)  # retried seat: same answer, no extra days
    assert again.status_code == 200 and again.json()["pro_until"] == r.json()["pro_until"]


def test_portal_existing_user_needs_confirm_then_extends(env):
    until = (NOW() + timedelta(days=20)).replace(microsecond=0)  # Mongo keeps milliseconds only
    env.add_user(uid="u9", phone="9123456780", pro_until=until)
    r = env.client.post("/api/portal/register-pro", json=SEAT, headers=K)
    assert r.status_code == 409
    assert r.json() == {"code": "already_registered", "pro": True, "pro_until": su.iso(until)}
    ok = env.client.post("/api/portal/register-pro", json={**SEAT, "confirm_existing": True}, headers=K)
    assert ok.status_code == 200 and ok.json()["existing"] is True
    assert env.user("u9")["pro_until"] == until + timedelta(days=365)
    again = env.client.post("/api/portal/register-pro", json={**SEAT, "confirm_existing": True}, headers=K)
    assert again.json() == ok.json() and env.user("u9")["pro_until"] == until + timedelta(days=365)


def test_portal_existing_free_user(env):
    env.add_user(uid="u8", phone="9123456780")
    r = env.client.post("/api/portal/register-pro", json=SEAT, headers=K)
    assert r.status_code == 409 and r.json() == {"code": "already_registered", "pro": False, "pro_until": None}
    ok = env.client.post("/api/portal/register-pro", json={**SEAT, "confirm_existing": True}, headers=K).json()
    assert ok["existing"] is True
    assert abs((env.user("u8")["pro_until"] - (NOW() + timedelta(days=365))).total_seconds()) < 5


def test_portal_used_seat_for_other_phone(env):
    env.client.post("/api/portal/register-pro", json=SEAT, headers=K)
    r = env.client.post("/api/portal/register-pro", json={**SEAT, "phone": "9000000001"}, headers=K)
    assert r.status_code == 409 and r.json()["code"] == "seat_used"


# ---- Google refunds / voided purchases --------------------------------------------------------------------------
def test_sync_google_voided_ends_that_purchase_only(env, monkeypatch):
    env.add_user()
    env.flag()

    async def verify(product, token):
        return {"txn_id": "GPA." + token}

    async def consume(product, token):
        return None
    monkeypatch.setattr(sv, "verify_google", verify)
    monkeypatch.setattr(sv, "consume_google", consume)
    env.client.post("/api/subscriptions/play", json={"product_id": "pro_1m", "token": "tokA1"})
    env.client.post("/api/subscriptions/play", json={"product_id": "pro_3m", "token": "tokB2"})
    before = env.user()["pro_until"]
    calls = []
    pages = {"": {"items": [{"purchaseToken": "tokA1", "orderId": "GPA.other", "voidedTimeMillis": "1767225600000", "voidedReason": 1}],
                  "next": "p2"},
             "p2": {"items": [{"purchaseToken": "unknown", "orderId": "GPA.nope", "voidedTimeMillis": "1767225700000"}], "next": ""}}

    async def voided(start_ms, page_token=""):
        calls.append((start_ms, page_token))
        return pages[page_token]
    monkeypatch.setattr(sv, "google_voided", voided)
    now_ms = 1767230000000
    out = run(su.sync_google_voided(env.db, now_ms))
    assert out == {"checked": 2, "voided": 1, "users": 1, "cursor_ms": 1767225700000}
    assert calls[0][0] == now_ms - su.VOIDED_WINDOW_MS + 60_000 and calls[1][1] == "p2"
    # the 30 days of the refunded month are gone, the 91 days stay
    after = env.user()["pro_until"]
    assert abs((before - after).total_seconds() - 30 * 86400) < 5
    assert run(env.db.subscriptions.find_one({"purchase_token": "tokA1"}))["status"] == "voided"
    assert [h["plan_id"] for h in env.client.get("/api/subscriptions/me").json()["data"]["history"]] == ["m3"]
    # next run starts at the cursor; a replayed voided token grants nothing
    pages[""] = {"items": [], "next": ""}
    run(su.sync_google_voided(env.db, now_ms + 1000))
    assert calls[-1] == (1767225700000, "")
    r = env.client.post("/api/subscriptions/play", json={"product_id": "pro_1m", "token": "tokA1"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "voided" and env.user()["pro_until"] == after


def test_sync_voided_last_purchase_ends_pro(env, monkeypatch):
    env.add_user()
    run(su.grant(env.db, "u1", "m1", 30, "play", txn_id="GPA.9"))

    async def voided(start_ms, page_token=""):
        return {"items": [{"orderId": "GPA.9", "voidedTimeMillis": "1767225600000"}], "next": ""}
    monkeypatch.setattr(sv, "google_voided", voided)
    run(su.sync_google_voided(env.db))
    assert env.user()["pro_until"] is None and not su.is_pro(env.user())


def test_sync_voided_endpoint_needs_key(env, monkeypatch):
    async def voided(start_ms, page_token=""):
        return {"items": [], "next": ""}
    monkeypatch.setattr(sv, "google_voided", voided)
    app = env.client.app
    app.include_router(R.internal_router, prefix="/api")
    assert env.client.post("/api/internal/subscriptions/sync-voided").status_code == 401
    r = env.client.post("/api/internal/subscriptions/sync-voided", headers=K)
    assert r.status_code == 200 and r.json()["voided"] == 0


def test_google_voided_request(monkeypatch):
    monkeypatch.setattr(settings, "google_play_package", "com.example.app")
    monkeypatch.setattr(settings, "google_play_service_account_json", "/nonexistent.json")
    seen = []

    async def token(c):
        return "tkn"

    def handler(request):
        seen.append(request)
        return httpx.Response(200, json={"voidedPurchases": [{"orderId": "GPA.1"}], "tokenPagination": {"nextPageToken": "n2"}})
    real = httpx.AsyncClient
    monkeypatch.setattr(sv, "_google_access_token", token)
    monkeypatch.setattr(sv.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    out = run(sv.google_voided(123, "pg"))
    assert out == {"items": [{"orderId": "GPA.1"}], "next": "n2"}
    u = seen[0].url
    assert u.path.endswith("/applications/com.example.app/purchases/voidedpurchases")
    assert u.params["startTime"] == "123" and u.params["token"] == "pg" and seen[0].headers["authorization"] == "Bearer tkn"


# ---- iPhone (App Store) ----------------------------------------------------------------------------------------------
UID_A = "3f2b6c1e-8d4a-4f7b-9c2e-1a2b3c4d5e6f"
UID_B = "9a8b7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
IOS = {"X-App-Platform": "ios", "X-App-Version": "1.4.2"}


def _jws(claims):
    from jose import jwt as jj
    return jj.encode(claims, "k", algorithm="HS256")


def ios_flag(env, on=True):
    run(env.db.feature_flags.update_one({"key": "subscriptions_ios"}, {"$set": {"key": "subscriptions_ios", "enabled": on}}, upsert=True))


def test_iphone_never_pro_gated_until_ios_switch(env):
    env.add_user(uid=UID_A)
    env.user_id = UID_A
    env.flag()
    assert env.client.get("/api/subscriptions/me", headers=IOS).json()["data"] == {"enabled": False}
    assert env.client.get("/api/subscriptions/me", headers={"X-App-Platform": "android"}).json()["data"]["enabled"] is True
    assert env.client.get("/api/subscriptions/me").json()["data"]["enabled"] is True  # web sends no platform
    ios_flag(env)
    settings.apple_bundle_id, old = "com.jsleet.neet", settings.apple_bundle_id
    try:
        d = env.client.get("/api/subscriptions/me", headers=IOS).json()["data"]
        a = env.client.get("/api/subscriptions/me", headers={"X-App-Platform": "android"}).json()["data"]
    finally:
        settings.apple_bundle_id = old
    assert d["enabled"] is True and d["apple_account_token"] == UID_A
    assert [p["product_id"] for p in d["plans"]] == ["com.jsleet.neet.pro_1m", "com.jsleet.neet.pro_3m", "com.jsleet.neet.pro_6m", "com.jsleet.neet.pro_1y"]
    assert [p["product_id"] for p in a["plans"]] == ["pro_1m", "pro_3m", "pro_6m", "pro_1y"]
    ios_flag(env, False)
    env.flag(False)
    assert env.client.get("/api/subscriptions/me", headers=IOS).json()["data"] == {"enabled": False}


def test_apple_account_token_is_stable_uuid():
    assert su.apple_account_token(UID_A.upper()) == UID_A
    t = su.apple_account_token("legacy-id")
    assert t == su.apple_account_token("legacy-id") and len(t) == 36


def test_apple_grant_idempotent_and_account_checked(env, monkeypatch):
    monkeypatch.setattr(settings, "apple_bundle_id", "com.jsleet.neet")
    env.add_user(uid=UID_A)
    env.add_user(uid=UID_B, phone="9876543211")
    env.user_id = UID_A
    env.flag()
    ios_flag(env)
    seen = []

    async def verify(product, txn, token):
        seen.append(token)
        return {"txn_id": txn, "environment": "sandbox"}
    monkeypatch.setattr(sv, "verify_apple_pro", verify)
    a = env.client.post("/api/subscriptions/apple", json={"product_id": "com.jsleet.neet.pro_1y", "transaction_id": "2000000111"}, headers=IOS).json()["data"]
    b = env.client.post("/api/subscriptions/apple", json={"product_id": "com.jsleet.neet.pro_1y", "transaction_id": "2000000111"}, headers=IOS).json()["data"]
    assert a["plan_id"] == "y1" and not a["already"] and b["already"] and a["pro_until"] == b["pro_until"]
    assert seen == [UID_A, UID_A]
    sub = run(env.db.subscriptions.find_one({"txn_id": "2000000111"}))
    assert (sub["source"], sub["amount"], sub["days"], sub["environment"], sub["product_id"]) == ("apple", 1499, 365, "sandbox", "com.jsleet.neet.pro_1y")
    env.user_id = UID_B
    r = env.client.post("/api/subscriptions/apple", json={"product_id": "com.jsleet.neet.pro_1y", "transaction_id": "2000000111"}, headers=IOS)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_used"
    assert env.client.post("/api/subscriptions/apple", json={"product_id": "p99", "transaction_id": "1"}, headers=IOS).status_code == 400
    for wrong in ("pro_1m", "com.jsleet.jeemains.pro_1m", "com.jsleet.neet.p99"):  # plain Play id, another app's, unknown
        assert env.client.post("/api/subscriptions/apple", json={"product_id": wrong, "transaction_id": "1"}, headers=IOS).json()["detail"]["code"] == "unknown_product"
    assert env.client.post("/api/subscriptions/apple", json={"product_id": "pro_1m", "transaction_id": "abc"}, headers=IOS).status_code == 422


def test_apple_refused_when_ios_switch_off(env, monkeypatch):
    env.add_user(uid=UID_A)
    env.user_id = UID_A
    env.flag()
    r = env.client.post("/api/subscriptions/apple", json={"product_id": "pro_1m", "transaction_id": "5"}, headers=IOS)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_available"


def test_verify_apple_pro_checks_apple_record(monkeypatch):
    monkeypatch.setattr(settings, "apple_bundle_id", "com.jsleet.neet")
    rec = {"bundleId": "com.jsleet.neet", "productId": "pro_1m", "transactionId": 77, "environment": "sandbox", "appAccountToken": UID_A}

    async def fake(txn):
        return dict(rec)
    monkeypatch.setattr(sv, "apple_transaction", fake)
    assert run(sv.verify_apple_pro("pro_1m", "77", UID_A)) == {"txn_id": "77", "environment": "sandbox"}
    for bad, code in (({"appAccountToken": UID_B}, "invalid_purchase"), ({"productId": "pro_1y"}, "invalid_purchase"),
                      ({"bundleId": "x"}, "invalid_purchase"), ({"revocationDate": 1}, "not_paid")):
        rec.update(bad)
        with pytest.raises(pu.PurchaseError) as e:
            run(sv.verify_apple_pro("pro_1m", "77", UID_A))
        assert e.value.code == code
        rec.update({"appAccountToken": UID_A, "productId": "pro_1m", "bundleId": "com.jsleet.neet", "revocationDate": None})
    rec.pop("appAccountToken")
    assert run(sv.verify_apple_pro("pro_1m", "77", UID_A))["txn_id"] == "77"  # no token set by the app: accepted


def test_apple_transaction_tries_production_then_sandbox(monkeypatch):
    for k, v in (("apple_bundle_id", "b"), ("apple_issuer_id", "i"), ("apple_key_id", "k"), ("apple_private_key_path", "/x.p8"), ("apple_environment", "production")):
        monkeypatch.setattr(settings, k, v)
    monkeypatch.setattr(sv, "_apple_jwt", lambda: "tok")
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if "sandbox" not in request.url.host:
            return httpx.Response(404, json={"errorCode": 4040010})
        return httpx.Response(200, json={"signedTransactionInfo": _jws({"transactionId": "9", "bundleId": "b"})})
    real = httpx.AsyncClient
    monkeypatch.setattr(sv.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), timeout=kw.get("timeout")))
    t = run(sv.apple_transaction("9"))
    assert t["environment"] == "sandbox" and hosts == [sv.APPLE_HOSTS["production"], sv.APPLE_HOSTS["sandbox"]]
    monkeypatch.setattr(settings, "apple_accept_sandbox", False)
    hosts.clear()
    with pytest.raises(pu.PurchaseError):
        run(sv.apple_transaction("9"))
    assert hosts == [sv.APPLE_HOSTS["production"]]
    with pytest.raises(pu.PurchaseError):
        run(sv.apple_transaction("9; drop"))


def test_apple_refund_notification_ends_that_pro_only_if_apple_confirms(env, monkeypatch):
    env.add_user(uid=UID_A)
    monkeypatch.setattr(settings, "apple_bundle_id", "com.jsleet.neet")
    run(su.grant(env.db, UID_A, "m1", 30, "apple", txn_id="111"))
    run(su.grant(env.db, UID_A, "m3", 91, "play", txn_id="GPA.1"))
    before = env.user(UID_A)["pro_until"]
    apple = {"111": {"bundleId": "com.jsleet.neet", "productId": "pro_1m", "revocationDate": None}}

    async def fake(txn):
        if txn not in apple:
            raise pu.PurchaseError("invalid_purchase", "x")
        return dict(apple[txn])
    monkeypatch.setattr(sv, "apple_transaction", fake)

    def notify(ntype, txn):
        return env.client.post("/api/subscriptions/apple/notify", json={"signedPayload": _jws({"notificationType": ntype, "data": {"signedTransactionInfo": _jws({"transactionId": txn})}})})
    # a forged REFUND (Apple says not revoked) changes nothing
    assert notify("REFUND", "111").json()["ignored"] == "not revoked"
    assert env.user(UID_A)["pro_until"] == before
    assert notify("CONSUMPTION_REQUEST", "111").json()["ignored"] == "CONSUMPTION_REQUEST"
    assert notify("REFUND", "999").json()["ignored"] == "unknown transaction"
    apple["111"]["revocationDate"] = 1767225600000
    assert notify("REFUND", "111").json()["voided"] is True
    after = env.user(UID_A)["pro_until"]
    assert abs((before - after) - timedelta(days=30)) < timedelta(minutes=1)
    assert run(env.db.subscriptions.find_one({"txn_id": "111"}))["status"] == "voided"
    assert notify("REFUND", "111").json()["voided"] is False  # already voided: nothing more
    assert env.client.post("/api/subscriptions/apple/notify", json={"signedPayload": "not-a-jws-payload-at-all"}).status_code == 400


# ---- Play real-time developer notifications + hourly check ---------------------------------------------------------
import base64 as _b64  # noqa: E402
import json as _json  # noqa: E402


def _push(note):
    return {"message": {"data": _b64.b64encode(_json.dumps(note).encode()).decode(), "messageId": "1"}, "subscription": "s"}


@pytest.fixture
def rtdn(env, monkeypatch):
    monkeypatch.setattr(settings, "google_play_package", "com.jsleet.neetapp")
    seen = {"voided_calls": 0, "voided": [], "state": {}}

    async def auth(h):
        if h != "Bearer good":
            raise pu.PurchaseError("unauthorized", "bad token")
        return {}

    async def voided(start_ms, page_token=""):
        seen["voided_calls"] += 1
        return {"items": seen["voided"], "next": ""}

    async def purchase(product, token):
        return seen["state"].get(token, {})
    monkeypatch.setattr(sv, "verify_pubsub_push", auth)
    monkeypatch.setattr(sv, "google_voided", voided)
    monkeypatch.setattr(sv, "google_purchase", purchase)
    env.add_user()
    run(su.grant(env.db, "u1", "m1", 30, "play", txn_id="GPA.1"))
    run(env.db.subscriptions.update_one({"txn_id": "GPA.1"}, {"$set": {"purchase_token": "tok1", "product_id": "pro_1m"}}))
    return seen


def _stages(env):
    return [e["stage"] for e in run(env.db.payment_events.find({}, {"_id": 0}).to_list(100))]


VOID = {"packageName": "com.jsleet.neetapp", "eventTimeMillis": "1767225600000",
        "voidedPurchaseNotification": {"purchaseToken": "tok1", "orderId": "GPA.1", "productType": 2, "refundType": 1}}


def test_rtdn_rejects_unsigned_push(env, rtdn):
    r = env.client.post("/api/subscriptions/google/notify", json=_push(VOID))
    assert r.status_code == 401 and su.is_pro(env.user()) and "rtdn_rejected" in _stages(env)


def test_rtdn_not_configured_is_503(env, monkeypatch):
    monkeypatch.setattr(settings, "google_rtdn_audience", "")
    r = env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer x"})
    assert r.status_code == 503


def test_rtdn_test_message_logged(env, rtdn):
    r = env.client.post("/api/subscriptions/google/notify", json=_push({"packageName": "com.jsleet.neetapp", "testNotification": {"version": "1.0"}}),
                        headers={"Authorization": "Bearer good"})
    assert r.status_code == 200 and r.json()["test"] and "rtdn_test" in _stages(env)


def test_rtdn_confirmed_refund_ends_pro(env, rtdn):
    rtdn["voided"] = [{"orderId": "GPA.1", "purchaseToken": "tok1"}]
    r = env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer good"})
    assert r.status_code == 200 and r.json()["voided"]
    assert env.user()["pro_until"] is None
    row = run(env.db.subscriptions.find_one({"txn_id": "GPA.1"}))
    assert row["status"] == "voided" and row["voided_found_by"] == "instant_notice"
    # a repeat of the same notice changes nothing
    r = env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer good"})
    assert r.json()["voided"] is False and "void_no_match" in _stages(env)


def test_rtdn_unconfirmed_refund_keeps_pro(env, rtdn):
    r = env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer good"})
    assert r.status_code == 200 and r.json()["voided"] is False and su.is_pro(env.user()) and "void_unconfirmed" in _stages(env)


def test_rtdn_confirmed_by_purchase_state(env, rtdn):
    rtdn["state"]["tok1"] = {"purchaseState": 1}
    assert env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer good"}).json()["voided"]


def test_rtdn_other_app_and_bad_message(env, rtdn):
    other = dict(VOID, packageName="com.other")
    assert env.client.post("/api/subscriptions/google/notify", json=_push(other), headers={"Authorization": "Bearer good"}).json()["ignored"]
    bad = env.client.post("/api/subscriptions/google/notify", json={"message": {"data": "!!"}}, headers={"Authorization": "Bearer good"})
    assert bad.status_code == 200 and su.is_pro(env.user())


def test_rtdn_store_down_is_503(env, rtdn, monkeypatch):
    async def down(start_ms, page_token=""):
        raise httpx.ConnectError("down")
    monkeypatch.setattr(sv, "google_voided", down)
    r = env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer good"})
    assert r.status_code == 503 and su.is_pro(env.user())


def test_rtdn_one_time_logged(env, rtdn):
    note = {"packageName": "com.jsleet.neetapp", "oneTimeProductNotification": {"notificationType": 1, "purchaseToken": "tok1", "sku": "pro_1m"}}
    assert env.client.post("/api/subscriptions/google/notify", json=_push(note), headers={"Authorization": "Bearer good"}).json()["one_time"] == "PURCHASED"
    ev = run(env.db.payment_events.find_one({"stage": "rtdn_one_time"}))
    assert ev["user_id"] == "u1" and ev["detail"] == "PURCHASED"


def test_hourly_check_voided_list_and_order_scan(env, rtdn, monkeypatch):
    monkeypatch.setattr(settings, "google_play_service_account_json", "/x.json")
    run(su.grant(env.db, "u1", "m3", 91, "play", txn_id="GPA.2"))
    run(env.db.subscriptions.update_one({"txn_id": "GPA.2"}, {"$set": {"purchase_token": "tok2", "product_id": "pro_3m"}}))
    rtdn["voided"] = [{"orderId": "GPA.1", "voidedTimeMillis": "1767225600000"}]
    rtdn["state"]["tok2"] = {"purchaseState": 1}
    out = run(su.hourly_store_check(env.db))
    assert out["voided_list"]["voided"] == 1 and out["order_scan"]["voided"] == 1
    assert env.user()["pro_until"] is None
    st = _stages(env)
    assert st.count("sub_voided") == 2 and "hourly_check" in st


def test_hourly_check_skips_without_google(env, monkeypatch):
    monkeypatch.setattr(settings, "google_play_package", "")
    assert run(su.hourly_store_check(env.db)) == {"skipped": "Google Play not configured"}


def test_verify_pubsub_push_checks_sender(monkeypatch):
    monkeypatch.setattr(settings, "google_rtdn_audience", "https://api.example/notify")
    monkeypatch.setattr(settings, "google_rtdn_push_email", "push@proj.iam.gserviceaccount.com")

    async def certs():
        return {"keys": []}
    monkeypatch.setattr(sv, "_google_certs", certs)
    for claims, code in (({"iss": "https://accounts.google.com", "email": "push@proj.iam.gserviceaccount.com", "email_verified": True}, None),
                         ({"iss": "https://evil.com", "email": "push@proj.iam.gserviceaccount.com", "email_verified": True}, "unauthorized"),
                         ({"iss": "accounts.google.com", "email": "other@x.com", "email_verified": True}, "unauthorized")):
        monkeypatch.setattr(sv.jwt, "decode", lambda *a, _c=claims, **k: _c)
        if code:
            with pytest.raises(pu.PurchaseError) as e:
                run(sv.verify_pubsub_push("Bearer t"))
            assert e.value.code == code
        else:
            assert run(sv.verify_pubsub_push("Bearer t"))["email"].startswith("push@")
    with pytest.raises(pu.PurchaseError):
        run(sv.verify_pubsub_push("Basic x"))


# ---- admin refunds ------------------------------------------------------------------------------------------------
def test_admin_refund_play_ends_pro_and_logs(env, rtdn, monkeypatch):
    env.client.app.include_router(R.internal_router, prefix="/api")
    calls = []

    async def refund(order_id):
        calls.append(order_id)
    monkeypatch.setattr(sv, "refund_google", refund)
    body = {"txn_id": "GPA.1", "by": "admin:owner", "reason": "test"}
    assert env.client.post("/api/internal/subscriptions/refund", json=body).status_code == 401
    r = env.client.post("/api/internal/subscriptions/refund", json=body, headers=K)
    assert r.status_code == 200 and r.json()["refunded"] and calls == ["GPA.1"] and env.user()["pro_until"] is None
    row = run(env.db.subscriptions.find_one({"txn_id": "GPA.1"}))
    assert row["voided_found_by"] == "admin_refund" and row["refunded_by"] == "admin:owner"
    assert {"refund_requested", "sub_voided"} <= set(_stages(env))
    assert env.client.post("/api/internal/subscriptions/refund", json=body, headers=K).status_code == 409
    # the instant notice that Google sends afterwards finds nothing left to void
    rtdn["voided"] = [{"orderId": "GPA.1"}]
    assert env.client.post("/api/subscriptions/google/notify", json=_push(VOID), headers={"Authorization": "Bearer good"}).json()["voided"] is False


def test_admin_refund_refused_keeps_pro(env, rtdn, monkeypatch):
    env.client.app.include_router(R.internal_router, prefix="/api")

    async def refund(order_id):
        raise pu.PurchaseError("refund_refused", "Google: permission denied")
    monkeypatch.setattr(sv, "refund_google", refund)
    r = env.client.post("/api/internal/subscriptions/refund", json={"txn_id": "GPA.1", "by": "a"}, headers=K)
    assert r.status_code == 502 and "permission" in r.json()["message"] and su.is_pro(env.user()) and "refund_failed" in _stages(env)


def test_admin_refund_apple_and_unknown(env, rtdn):
    env.client.app.include_router(R.internal_router, prefix="/api")
    run(su.grant(env.db, "u1", "m1", 30, "apple", txn_id="2000001"))
    assert env.client.post("/api/internal/subscriptions/refund", json={"txn_id": "2000001", "by": "a"}, headers=K).json()["code"] == "apple"
    assert env.client.post("/api/internal/subscriptions/refund", json={"txn_id": "nope", "by": "a"}, headers=K).status_code == 404


def test_refund_google_request(monkeypatch):
    monkeypatch.setattr(settings, "google_play_package", "com.example.app")
    monkeypatch.setattr(settings, "google_play_service_account_json", "/nonexistent.json")
    seen = []

    async def token(c):
        return "tkn"

    def handler(request):
        seen.append(request)
        return httpx.Response(204) if "GPA.ok" in str(request.url) else httpx.Response(403, json={"error": {"message": "no permission"}})
    real = httpx.AsyncClient
    monkeypatch.setattr(sv, "_google_access_token", token)
    monkeypatch.setattr(sv.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler)))
    run(sv.refund_google("GPA.ok"))
    assert seen[0].method == "POST" and seen[0].url.path.endswith("/applications/com.example.app/orders/GPA.ok:refund")
    assert seen[0].url.params["revoke"] == "true"
    with pytest.raises(pu.PurchaseError) as e:
        run(sv.refund_google("GPA.bad"))
    assert "no permission" in e.value.message
