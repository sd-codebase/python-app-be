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
