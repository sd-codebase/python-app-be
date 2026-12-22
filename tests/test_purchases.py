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
    def __init__(self, raw, sig):
        self._raw, self.headers = raw, {"x-razorpay-signature": sig}

    async def body(self):
        return self._raw


def webhook(env, monkeypatch, amount=9900, sig_ok=True, uid="u1"):
    monkeypatch.setattr(R.sv.settings, "razorpay_webhook_secret", "whsec")
    raw = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"id": "pay_1", "order_id": "order_1", "amount": amount, "currency": "INR", "notes": {"user_id": uid, "pack_id": "p99"}}}}}).encode()
    sig = hmac.new(b"whsec", raw, hashlib.sha256).hexdigest() if sig_ok else "bad"
    return asyncio.run(R.razorpay_webhook(WebhookReq(raw, sig)))


def test_razorpay_webhook_needs_signature_and_exact_amount_and_is_idempotent(env, monkeypatch):
    with pytest.raises(HTTPException):
        webhook(env, monkeypatch, sig_ok=False)
    assert "webhook_bad_signature" in stages(env) and env.credit_ledger.docs == []
    assert webhook(env, monkeypatch, amount=100).get("ignored")  # wrong amount is not credited
    webhook(env, monkeypatch)
    webhook(env, monkeypatch)  # Razorpay retries
    paid = [d for d in env.credit_ledger.docs if d["type"] == "purchase"]
    assert len(paid) == 1 and paid[0]["delta"] == 300
    assert "webhook_ignored" in stages(env) and "granted" in stages(env)
