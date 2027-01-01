import asyncio

import pytest
from fastapi import HTTPException

from app.admin import payments as P
from app.utils import credits as cr


def test_pack_validation_accepts_good_and_rejects_bad():
    good = [{"id": "p99", "price": 99, "credits": {"ios": 200, "android": 250, "web": 300}, "extra": "dropped"}]
    assert P._valid_packs(good) == [{"id": "p99", "price": 99, "credits": {"ios": 200, "android": 250, "web": 300}}]
    for bad in ([], "x", [{"id": "a", "price": 0, "credits": {"ios": 1, "android": 1, "web": 1}}],
                [{"id": "a", "price": 5, "credits": {"ios": 1, "android": 1}}],
                [{"id": "a", "price": 5, "credits": {"ios": 1, "android": 1, "web": 0}}],
                good + good):
        with pytest.raises(HTTPException):
            P._valid_packs(bad)


class Coll:
    def __init__(self):
        self.docs = []

    async def create_index(self, *a, **k):
        return None

    async def insert_one(self, d):
        self.docs.append(d)

    async def find_one(self, q, proj=None):
        return next((d for d in self.docs if all(d.get(k) == v for k, v in q.items())), None)

    async def find_one_and_update(self, q, upd, return_document=None, **k):
        d = await self.find_one(q)
        if d:
            for kk, v in upd.get("$inc", {}).items():
                d[kk] = d.get(kk, 0) + v
            d.update(upd.get("$set", {}))
        return d


class DB:
    def __init__(self):
        self.users, self.feature_flags = Coll(), Coll()
        self.credit_wallets, self.credit_ledger, self.ad_ssv = Coll(), Coll(), Coll()
        self.users.docs.append({"id": "u1"})
        self.credit_wallets.docs.append({"user_id": "u1", "balance": 10})


def test_admin_adjust_writes_a_ledger_row_with_the_admin_and_reason(monkeypatch):
    db, audits = DB(), []

    async def audit(*a, **k):
        audits.append((a, k))

    monkeypatch.setattr(P, "app_db", lambda app: db)
    monkeypatch.setattr(P, "edit_db", lambda app: db)
    monkeypatch.setattr(P, "audit", audit)
    cr._indexed = True
    s = {"admin_id": "adm-1"}
    r = asyncio.run(P.adjust("neet", "u1", P.Adjust(amount=50, reason="Rating reward"), None, s))
    assert r["data"]["balance"] == 60
    row = db.credit_ledger.docs[-1]
    assert (row["type"], row["delta"], row["reason"], row["by"]) == ("admin_credit", 50, "Rating reward", "adm-1")
    with pytest.raises(HTTPException):  # more than the balance cannot be taken
        asyncio.run(P.adjust("neet", "u1", P.Adjust(amount=-500, reason="Fix error"), None, s))
    with pytest.raises(HTTPException):  # above the cap
        asyncio.run(P.adjust("neet", "u1", P.Adjust(amount=6000, reason="Too much"), None, s))
    assert len(audits) == 1  # the admin audit holds the change too


def test_gateway_switches_are_saved_and_audited(monkeypatch):
    saved, audits = {}, []

    class FF:
        async def update_one(self, q, upd, upsert=False):
            saved.update(upd["$set"])

        async def find_one(self, q, proj=None):
            return {"value": saved["value"]} if saved else None

    class D:
        feature_flags = FF()

    async def audit(*a, **k):
        audits.append(k)

    monkeypatch.setattr(P, "edit_db", lambda app: D())
    monkeypatch.setattr(P, "app_db", lambda app: D())
    monkeypatch.setattr(P, "audit", audit)
    assert asyncio.run(P.gateways("neet"))["data"] == {"phonepe": True, "razorpay": True}  # nothing saved: both on
    asyncio.run(P.save_gateways("neet", P.GatewaysBody(phonepe=True, razorpay=False), None, {"admin_id": "a1"}))
    assert saved["value"] == {"phonepe": True, "razorpay": False} and audits[0]["razorpay"] is False
    assert asyncio.run(P.gateways("neet"))["data"] == {"phonepe": True, "razorpay": False}


# ---- Pro orders, summary, refund ---------------------------------------------------------------------------------
from datetime import datetime as _dt  # noqa: E402

import httpx as _httpx  # noqa: E402
from mongomock_motor import AsyncMongoMockClient  # noqa: E402


def _run(c):
    return asyncio.new_event_loop().run_until_complete(c)


@pytest.fixture
def pro_db(monkeypatch):
    db = AsyncMongoMockClient()["neet"]
    now = _dt.utcnow()
    _run(db.users.insert_one({"id": "u1", "full_name": "Asha", "whatsapp_number": "9876543210", "pro_until": None}))
    _run(db.subscriptions.insert_many([
        {"id": "s1", "user_id": "u1", "plan_id": "m1", "source": "play", "amount": 249, "status": "voided", "txn_id": "GPA.1", "created_at": now,
         "purchase_token": "secret-tok", "voided_found_by": "hourly_voided_list"},
        {"id": "s2", "user_id": "u1", "plan_id": "m3", "source": "play", "amount": 599, "status": "active", "txn_id": "GPA.2", "created_at": now},
        {"id": "s3", "user_id": "u1", "plan_id": "trial", "source": "trial", "amount": 0, "status": "active", "txn_id": "trial:u1", "created_at": now}]))
    _run(db.payment_events.insert_one({"id": "e1", "at": now, "stage": "hourly_check", "provider": "google", "detail": "voided 1"}))
    monkeypatch.setattr(P, "app_db", lambda app: db)
    monkeypatch.setattr(P, "any_app_db", lambda app: db)
    audits = []

    async def fake_audit(action, admin_id=None, request=None, **d):
        audits.append((action, d))
    monkeypatch.setattr(P, "audit", fake_audit)
    return db, audits


def test_pro_summary_counts_sales_and_refunds(pro_db):
    d = _run(P.pro_summary("neet"))["data"]
    assert d["all_time"]["play"] == {"count": 2, "rupees": 848, "refunded": 1, "refunded_rupees": 249}
    assert d["last_check"]["stage"] == "hourly_check" and d["refund_available"] is True


def test_pro_orders_lists_newest_hides_tokens_and_masks_phones(pro_db):
    d = _run(P.pro_orders("neet", source=None, status=None, paid_only=True, page=1, size=20, show_phones=False))["data"]
    assert d["total"] == 2 and all("purchase_token" not in r for r in d["items"])
    assert "9876543210" not in str(d["items"]) and d["items"][0]["user_name"] == "Asha"


def test_refund_calls_app_backend_and_audits(pro_db, monkeypatch):
    _, audits = pro_db
    monkeypatch.setattr(P, "_portal_key", lambda folder: "k")
    seen = []

    def handler(req):
        seen.append(req)
        return _httpx.Response(200, json={"refunded": True, "user_id": "u1", "pro_until": None})
    real = _httpx.AsyncClient
    monkeypatch.setattr(_httpx, "AsyncClient", lambda **kw: real(transport=_httpx.MockTransport(handler)))
    out = _run(P.refund_order("neet", P.RefundBody(txn_id="GPA.2", reason="test refund"), None, {"admin_id": "a1"}))
    assert out["data"]["refunded"] and str(seen[0].url) == "http://127.0.0.1:8051/api/internal/subscriptions/refund"
    assert seen[0].headers["x-portal-key"] == "k" and audits[0][0] == "pro_refund"


def test_refund_refused_is_reported(pro_db, monkeypatch):
    _, audits = pro_db
    monkeypatch.setattr(P, "_portal_key", lambda folder: "k")
    real = _httpx.AsyncClient
    monkeypatch.setattr(_httpx, "AsyncClient", lambda **kw: real(transport=_httpx.MockTransport(
        lambda r: _httpx.Response(502, json={"code": "refund_failed", "message": "Google: permission denied"}))))
    with pytest.raises(HTTPException) as e:
        _run(P.refund_order("neet", P.RefundBody(txn_id="GPA.2", reason="test refund"), None, {"admin_id": "a1"}))
    assert "permission" in e.value.detail and audits[0][0] == "pro_refund_failed"


def test_refund_without_key_or_order(pro_db, monkeypatch):
    monkeypatch.setattr(P, "_portal_key", lambda folder: "")
    with pytest.raises(HTTPException) as e:
        _run(P.refund_order("neet", P.RefundBody(txn_id="GPA.2", reason="xyz"), None, {"admin_id": "a1"}))
    assert e.value.status_code == 503
    monkeypatch.setattr(P, "_portal_key", lambda folder: "k")
    with pytest.raises(HTTPException) as e:
        _run(P.refund_order("neet", P.RefundBody(txn_id="nope", reason="xyz"), None, {"admin_id": "a1"}))
    assert e.value.status_code == 404


def test_school_apps_have_refund_backends():
    assert P.APP_BACKENDS["std4"] == (8057, "scholarship4-backend")
    assert P.APP_BACKENDS["std7"] == (8058, "scholarship7-backend")
    assert P.APP_BACKENDS["std18"] == (8059, "school18-backend")
    from app.admin.db import ALL_APPS
    assert set(P.APP_BACKENDS) == set(ALL_APPS)


def test_school_refund_calls_school_backend(pro_db, monkeypatch):
    monkeypatch.setattr(P, "_portal_key", lambda folder: "k" if folder == "school18-backend" else "")
    seen = []

    def handler(r):
        seen.append(r)
        return _httpx.Response(200, json={"refunded": True})
    real = _httpx.AsyncClient
    monkeypatch.setattr(_httpx, "AsyncClient", lambda **kw: real(transport=_httpx.MockTransport(handler), **kw))
    _run(P.refund_order("std18", P.RefundBody(txn_id="GPA.2", reason="test refund"), None, {"admin_id": "a1"}))
    assert str(seen[0].url) == "http://127.0.0.1:8059/api/internal/subscriptions/refund"


def test_pro_summary_refund_available_for_school(pro_db):
    d = _run(P.pro_summary("std7"))["data"]
    assert d["refund_available"] is True


def test_apps_list_adds_school_apps_only_when_asked():
    from app.admin import overview as O
    plain = _run(O.apps())["data"]
    both = _run(O.apps(with_school=True))["data"]
    assert len(plain) == 7 and not any(a.get("school") for a in plain)
    assert [a["key"] for a in both if a.get("school")] == ["std4", "std7", "std18"]
