import asyncio
import hashlib
import hmac
import json

import pytest
from fastapi import HTTPException
from pymongo.errors import DuplicateKeyError
from starlette.requests import Request

from app.routes import purchases as R
from app.utils import credits as cr
from app.utils import purchases as pu


class Coll:
    def __init__(self, unique=None):
        self.docs, self.unique = [], unique

    async def create_index(self, *a, **k):
        return None

    async def insert_one(self, d):
        if self.unique and any(all(x.get(k) == d.get(k) for k in self.unique) for x in self.docs):
            raise DuplicateKeyError("dup")
        self.docs.append(d)

    async def find_one(self, q, proj=None):
        for d in self.docs:
            if all(d.get(k) == v for k, v in q.items()):
                return d
        return None

    async def find_one_and_update(self, q, upd, return_document=None):
        d = await self.find_one(q)
        if d:
            for k, v in upd.get("$inc", {}).items():
                d[k] = d.get(k, 0) + v
        return d


class DB:
    def __init__(self):
        self.purchases = Coll(("provider", "txn_id"))
        self.payment_events = Coll()
        self.credit_wallets = Coll(("user_id",))
        self.credit_ledger = Coll(("idem_key",))
        self.users = Coll()
        self.users.docs.append({"id": "u1"})
        self.users.docs.append({"id": "u2"})


def req(platform="android", body=b""):
    return Request({"type": "http", "method": "POST", "headers": [(b"x-app-platform", platform.encode())], "query_string": b"", "path": "/", "client": ("1.1.1.1", 1)})


@pytest.fixture
def env(monkeypatch):
    db = DB()

    async def flag(*a, **k):
        return True

    async def setting(db_, key, default=None, *a, **k):
        return default

    monkeypatch.setattr(R, "get_database", lambda: db)
    monkeypatch.setattr(R, "flag_on", flag)
    monkeypatch.setattr(R, "get_setting", setting)
    cr._indexed = True
    return db


def stages(db):
    return [e["stage"] for e in db.payment_events.docs]


def test_google_purchase_adds_platform_credits_once_and_logs_every_step(env, monkeypatch):
    calls = []

    async def verify(pid, tok):
        return {"txn_id": "GPA.1"}

    async def consume(pid, tok):
        calls.append(tok)

    monkeypatch.setattr(R.sv, "verify_google", verify)
    monkeypatch.setattr(R.sv, "consume_google", consume)
    body = R.StoreBody(product_id="p99", token="token-aaaaa")
    a = asyncio.run(R.google_purchase.__wrapped__(req(), body, {"id": "u1"}))
    b = asyncio.run(R.google_purchase.__wrapped__(req(), body, {"id": "u1"}))  # the app retries
    assert a.data["credits"] == 250 and a.data["balance"] == 500 + 250  # 500 free grant + Android pack
    assert b.data["balance"] == a.data["balance"]  # nothing added twice
    assert len(env.purchases.docs) == 1
    assert "request_received" in stages(env) and "store_verified" in stages(env) and "granted" in stages(env) and "consumed" in stages(env) and "repeat_request" in stages(env)


def test_same_purchase_cannot_be_replayed_on_another_account(env, monkeypatch):
    async def verify(pid, tok):
        return {"txn_id": "GPA.2"}

    async def consume(pid, tok):
        return None

    monkeypatch.setattr(R.sv, "verify_google", verify)
    monkeypatch.setattr(R.sv, "consume_google", consume)
    body = R.StoreBody(product_id="p299", token="token-bbbbb")
    asyncio.run(R.google_purchase.__wrapped__(req(), body, {"id": "u1"}))
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.google_purchase.__wrapped__(req(), body, {"id": "u2"}))
    assert e.value.status_code == 400 and e.value.detail["code"] == "already_used"
    assert "refused" in stages(env)


def test_unknown_product_and_unpaid_and_unconfigured_store_credit_nothing(env, monkeypatch):
    with pytest.raises(HTTPException):
        asyncio.run(R.apple_purchase.__wrapped__(req("ios"), R.StoreBody(product_id="hack", token="12345"), {"id": "u1"}))

    async def unpaid(pid, tok):
        raise pu.PurchaseError("not_paid", "pending")

    monkeypatch.setattr(R.sv, "verify_apple", unpaid)
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.apple_purchase.__wrapped__(req("ios"), R.StoreBody(product_id="p99", token="12345"), {"id": "u1"}))
    assert e.value.status_code == 402
    with pytest.raises(HTTPException) as e:  # no credentials set: real verifier refuses
        asyncio.run(R.google_purchase.__wrapped__(req(), R.StoreBody(product_id="p99", token="token-ccccc"), {"id": "u1"}))
    assert e.value.status_code == 503
    assert env.purchases.docs == [] and env.credit_ledger.docs == []


def test_apple_pack_gives_ios_credits(env, monkeypatch):
    async def verify(pid, tok):
        return {"txn_id": "2000001"}

    monkeypatch.setattr(R.sv, "verify_apple", verify)
    r = asyncio.run(R.apple_purchase.__wrapped__(req("ios"), R.StoreBody(product_id="p499", token="2000001"), {"id": "u1"}))
    assert r.data["credits"] == 1000


def test_packs_show_only_the_callers_platform_credits(env):
    r = asyncio.run(R.list_packs(req("ios"), {"id": "u1"}))
    assert [p["credits"] for p in r.data["packs"]] == [200, 600, 1000, 2200]
    r = asyncio.run(R.list_packs(req("android"), {"id": "u1"}))
    assert [p["credits"] for p in r.data["packs"]] == [250, 800, 1500, 3300]


class WebhookReq:
    def __init__(self, raw, auth):
        self._raw, self.headers = raw, {"authorization": auth}

    async def body(self):
        return self._raw


def auth_header():
    return hashlib.sha256(b"hookuser:hookpass").hexdigest()


@pytest.fixture
def web(env, monkeypatch):
    env.web_orders = Coll(("merchant_order_id",))
    status = {"state": "COMPLETED", "amount": 29900}

    async def create(amount, oid, redirect):
        return {"redirect_url": "https://pay.example/" + oid, "order_id": "OMO1"}

    async def st(oid):
        return dict(status)

    monkeypatch.setattr(R.settings, "web_app_url", "https://entrancemocktest.in/neet/")
    monkeypatch.setattr(R.sv.settings, "phonepe_webhook_username", "hookuser")
    monkeypatch.setattr(R.sv.settings, "phonepe_webhook_password", "hookpass")
    monkeypatch.setattr(R.sv, "create_phonepe_order", create)
    monkeypatch.setattr(R.sv, "phonepe_order_status", st)
    return status


def start(env, uid="u1", pack="p299"):
    r = asyncio.run(R.web_order.__wrapped__(req("web"), R.OrderBody(pack_id=pack), {"id": uid}))
    return r.data["merchant_order_id"]


def hook(oid, ev="checkout.order.completed", auth=None):
    raw = json.dumps({"event": ev, "payload": {"merchantOrderId": oid, "state": "COMPLETED", "amount": 1}}).encode()
    return asyncio.run(R.phonepe_webhook(WebhookReq(raw, auth if auth is not None else auth_header())))


def test_web_order_is_remembered_and_the_amount_comes_from_the_pack(env, web):
    oid = start(env)
    o = env.web_orders.docs[0]
    assert o["merchant_order_id"] == oid and o["user_id"] == "u1" and o["price"] == 299
    assert "order_created" in stages(env)


def test_return_page_credits_once_and_webhook_afterwards_adds_nothing(env, web):
    oid = start(env)
    r = asyncio.run(R.web_confirm.__wrapped__(req("web"), R.ConfirmBody(merchant_order_id=oid), {"id": "u1"}))
    assert r.data["state"] == "COMPLETED" and r.data["credits"] == 1000
    hook(oid)  # PhonePe's webhook arrives too
    asyncio.run(R.web_confirm.__wrapped__(req("web"), R.ConfirmBody(merchant_order_id=oid), {"id": "u1"}))  # page refreshed
    paid = [d for d in env.credit_ledger.docs if d["type"] == "purchase"]
    assert len(paid) == 1 and paid[0]["delta"] == 1000


def test_webhook_alone_credits_when_the_student_never_comes_back(env, web):
    oid = start(env)
    hook(oid)
    assert [d["delta"] for d in env.credit_ledger.docs if d["type"] == "purchase"] == [1000]


def test_webhook_needs_credentials_and_unpaid_or_mismatched_orders_credit_nothing(env, web):
    oid = start(env)
    with pytest.raises(HTTPException) as e:
        hook(oid, auth="wrong")
    assert e.value.status_code == 401 and "webhook_bad_signature" in stages(env)
    web["state"] = "PENDING"
    hook(oid)
    assert env.credit_ledger.docs == []  # not paid yet
    web.update(state="COMPLETED", amount=100)  # paid less than the pack costs
    hook(oid)
    assert env.credit_ledger.docs == [] and "refused" in stages(env)
    hook("ord_unknownunknown")  # an order we never made
    assert env.credit_ledger.docs == [] and "webhook_ignored" in stages(env)


def test_another_student_cannot_confirm_someone_elses_order(env, web):
    oid = start(env, "u1")
    with pytest.raises(HTTPException) as e:
        asyncio.run(R.web_confirm.__wrapped__(req("web"), R.ConfirmBody(merchant_order_id=oid), {"id": "u2"}))
    assert e.value.status_code == 404
    assert env.credit_ledger.docs == []


# ---- two web gateways ----
@pytest.fixture
def rzp(env, web, monkeypatch):
    pay = {"status": "captured", "order_id": "order_RZ1", "amount": 29900, "currency": "INR"}

    async def create(amount, receipt):
        return {"razorpay_order_id": "order_RZ1", "amount": amount * 100, "currency": "INR", "key_id": "rzp_test"}

    async def get(pid):
        return dict(pay)

    monkeypatch.setattr(R.sv.settings, "razorpay_key_secret", "secret")
    monkeypatch.setattr(R.sv.settings, "razorpay_webhook_secret", "whsec")
    monkeypatch.setattr(R.sv, "create_razorpay_order", create)
    monkeypatch.setattr(R.sv, "razorpay_payment", get)
    return pay


def rz_start(uid="u1"):
    r = asyncio.run(R.web_order.__wrapped__(req("web"), R.OrderBody(pack_id="p299", gateway="razorpay"), {"id": uid}))
    return r.data


def rz_sig(order, pay_id):
    return hmac.new(b"secret", f"{order}|{pay_id}".encode(), hashlib.sha256).hexdigest()


def test_razorpay_checkout_credits_once_and_webhook_adds_nothing_more(env, rzp):
    d = rz_start()
    assert d["gateway"] == "razorpay" and d["razorpay"]["razorpay_order_id"] == "order_RZ1"
    c = R.RazorpayConfirm(merchant_order_id=d["merchant_order_id"], payment_id="pay_1", signature=rz_sig("order_RZ1", "pay_1"))
    r = asyncio.run(R.confirm_razorpay.__wrapped__(req("web"), c, {"id": "u1"}))
    assert r.data["state"] == "COMPLETED" and r.data["credits"] == 1000
    raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_1", "order_id": "order_RZ1"}}}}).encode()
    asyncio.run(R.razorpay_webhook(RzWebhookReq(raw, hmac.new(b"whsec", raw, hashlib.sha256).hexdigest())))
    assert [x["delta"] for x in env.credit_ledger.docs if x["type"] == "purchase"] == [1000]
    assert env.purchases.docs[0]["provider"] == "razorpay"


class RzWebhookReq:
    def __init__(self, raw, sig):
        self._raw, self.headers = raw, {"x-razorpay-signature": sig}

    async def body(self):
        return self._raw


def test_razorpay_bad_signature_wrong_amount_and_other_students_credit_nothing(env, rzp):
    d = rz_start()
    oid = d["merchant_order_id"]
    with pytest.raises(HTTPException):
        asyncio.run(R.confirm_razorpay.__wrapped__(req("web"), R.RazorpayConfirm(merchant_order_id=oid, payment_id="pay_1", signature="x" * 20), {"id": "u1"}))
    ok = R.RazorpayConfirm(merchant_order_id=oid, payment_id="pay_1", signature=rz_sig("order_RZ1", "pay_1"))
    with pytest.raises(HTTPException):  # not the student who started it
        asyncio.run(R.confirm_razorpay.__wrapped__(req("web"), ok, {"id": "u2"}))
    rzp.update(amount=100)  # paid less than the pack costs
    with pytest.raises(HTTPException):
        asyncio.run(R.confirm_razorpay.__wrapped__(req("web"), ok, {"id": "u1"}))
    assert env.credit_ledger.docs == []


def test_admin_switches_decide_which_gateways_are_offered(env, web, monkeypatch):
    async def setting(db_, key, default=None, *a, **k):
        return {"phonepe": True, "razorpay": False} if key == "web_gateways" else default

    monkeypatch.setattr(R, "get_setting", setting)
    r = asyncio.run(R.list_packs(req("web"), {"id": "u1"}))
    assert r.data["gateways"] == ["phonepe"]
    with pytest.raises(HTTPException) as e:  # razorpay is off
        asyncio.run(R.web_order.__wrapped__(req("web"), R.OrderBody(pack_id="p299", gateway="razorpay"), {"id": "u1"}))
    assert e.value.status_code == 403
    assert start(env)  # no gateway named: the one that is on

    async def both(db_, key, default=None, *a, **k):
        return default

    monkeypatch.setattr(R, "get_setting", both)
    assert asyncio.run(R.list_packs(req("web"), {"id": "u1"})).data["gateways"] == ["phonepe", "razorpay"]
