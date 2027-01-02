import asyncio

import pytest
from fastapi import HTTPException

from app.admin import switches as S


class Cursor:
    def __init__(self, docs):
        self.docs = docs

    def __aiter__(self):
        self._it = iter(self.docs)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration

    def sort(self, *a):
        return self

    async def to_list(self, n):
        return self.docs[:n]


def match(d, q):
    for k, v in q.items():
        if isinstance(v, dict) and "$in" in v:
            if d.get(k) not in v["$in"]:
                return False
        elif isinstance(v, dict) and "$in" not in v:
            if d.get(k) != v:
                return False
        elif d.get(k) != v:
            return False
    return True


class Coll:
    def __init__(self, docs=None):
        self.docs = docs or []

    def find(self, q=None, proj=None):
        return Cursor([dict(d) for d in self.docs if match(d, q or {})])

    async def find_one(self, q, proj=None):
        return next((d for d in self.docs if match(d, q)), None)

    async def update_one(self, q, upd, upsert=False):
        d = await self.find_one(q)
        if d is None and upsert:
            d = dict(q)
            d.update(upd.get("$setOnInsert", {}))
            self.docs.append(d)
        if d is not None:
            d.update(upd.get("$set", {}))

    async def insert_one(self, d):
        self.docs.append(d)


class DB:
    def __init__(self, docs):
        self.feature_flags = Coll(docs)
        self.users = Coll([{"id": "demo-id"}, {"id": "owner-id"}])


class Panel:
    def __init__(self):
        self.admins = Coll([{"id": "adm1", "whatsapp_number": "9000000001"}])
        self.admin_audit = Coll()


def setup(monkeypatch, docs):
    db, panel, audits = DB(docs), Panel(), []

    async def audit(*a, **k):
        audits.append((a, k))

    monkeypatch.setattr(S, "any_app_db", lambda app: db)
    monkeypatch.setattr(S, "any_edit_db", lambda app: db)
    monkeypatch.setattr(S, "panel", lambda: panel)
    monkeypatch.setattr(S, "audit", audit)
    return db, audits


READY = [
    {"key": "sms_otp", "enabled": False, "allow_users": ["u1"]},
    {"key": "server_fast2sms_api_key", "type": "string", "value": "secret-key-value-1234567890"},
    {"key": "server_fast2sms_sender_id", "type": "string", "value": "TSTEXA"},
    {"key": "server_fast2sms_message_id", "type": "string", "value": "240265"},
]
SESSION = {"admin_id": "adm1"}


def test_list_covers_all_10_apps_and_never_returns_the_key(monkeypatch):
    setup(monkeypatch, [dict(d) for d in READY])
    data = asyncio.run(S.list_switches())["data"]
    assert len(data["apps"]) == 10 and {"std4", "std7", "std18", "policebharti"} <= {a["app"] for a in data["apps"]}
    sw = data["apps"][0]["switches"]["sms_otp"]
    assert sw["enabled"] is False and sw["ready"] is True and sw["test_users"] == 1
    assert "secret-key-value" not in str(data)


def test_turn_on_and_off_writes_the_flag_and_the_audit(monkeypatch):
    db, audits = setup(monkeypatch, [dict(d) for d in READY])
    r = asyncio.run(S.set_switch("neet", "sms_otp", S.Change(enabled=True), None, SESSION))
    assert r["data"]["enabled"] is True and "ON for NEET" in r["message"]
    flag = next(d for d in db.feature_flags.docs if d["key"] == "sms_otp")
    assert flag["enabled"] is True and "9000000001" in flag["updated_by"] and flag["allow_users"] == ["u1"]
    asyncio.run(S.set_switch("neet", "sms_otp", S.Change(enabled=False), None, SESSION))
    assert flag["enabled"] is False
    assert [a[1]["new"] for a in audits] == [True, False] and audits[0][1]["app"] == "neet"


def test_turning_on_is_refused_while_the_key_is_empty(monkeypatch):
    docs = [dict(d) for d in READY]
    docs[1]["value"] = ""
    db, audits = setup(monkeypatch, docs)
    with pytest.raises(HTTPException) as e:
        asyncio.run(S.set_switch("std7", "sms_otp", S.Change(enabled=True), None, SESSION))
    assert "server_fast2sms_api_key" in e.value.detail and not audits
    asyncio.run(S.set_switch("std7", "sms_otp", S.Change(enabled=False), None, SESSION))  # OFF is always allowed


def test_unknown_switch_or_app_is_refused(monkeypatch):
    setup(monkeypatch, [dict(d) for d in READY])
    for app, key in (("neet", "credits"), ("nope", "sms_otp")):
        with pytest.raises(HTTPException):
            asyncio.run(S.set_switch(app, key, S.Change(enabled=True), None, SESSION))


def test_missing_flag_document_is_created_off(monkeypatch):
    db, _ = setup(monkeypatch, [dict(d) for d in READY[1:]])
    asyncio.run(S.set_switch("mpsc", "sms_otp", S.Change(enabled=False), None, SESSION))
    flag = next(d for d in db.feature_flags.docs if d["key"] == "sms_otp")
    assert flag["enabled"] is False and flag["allow_users"] == []


def test_missing_database_permission_gives_a_clear_message(monkeypatch):
    from pymongo.errors import OperationFailure
    db, audits = setup(monkeypatch, [dict(d) for d in READY])

    async def refuse(*a, **k):
        raise OperationFailure("not authorized", code=13)

    db.feature_flags.update_one = refuse
    with pytest.raises(HTTPException) as e:
        asyncio.run(S.set_switch("neet", "sms_otp", S.Change(enabled=False), None, SESSION))
    assert e.value.status_code == 503 and "permission" in e.value.detail and not audits


def test_list_has_known_and_existing_switches_but_no_settings(monkeypatch):
    setup(monkeypatch, [dict(d) for d in READY] + [{"key": "dpt_reattempt", "enabled": True}, {"key": "exam_year", "type": "int", "value": 2027}])
    data = asyncio.run(S.list_switches())["data"]
    keys = [s["key"] for s in data["switches"]]
    assert {"sms_otp", "payments", "subscriptions", "subscriptions_ios", "dpt_reattempt"} <= set(keys)
    assert "exam_year" not in keys and not any(k.startswith("server_") for k in keys)
    assert data["apps"][0]["switches"]["payments"]["exists"] is False


def test_rules_are_saved_checked_and_audited(monkeypatch):
    db, audits = setup(monkeypatch, [dict(d) for d in READY])
    body = S.Rules(rules=[S.Rule(platforms=["Android", " "], users=["demo-id", "demo-id"], min_app_version="1.4.2")])
    r = asyncio.run(S.set_rules("neet", "payments", body, None, SESSION))
    assert r["data"]["rules"] == [{"platforms": ["android"], "users": ["demo-id"], "min_app_version": "1.4.2", "max_app_version": None}]
    flag = next(d for d in db.feature_flags.docs if d["key"] == "payments")
    assert flag["enabled"] is False and flag["allow_users"] == []         # created off; master untouched
    assert audits[-1][0][0] == "switch_rules_changed" and audits[-1][1]["key"] == "payments"
    asyncio.run(S.set_rules("neet", "payments", S.Rules(rules=[]), None, SESSION))
    assert flag["rules"] == []


def test_bad_rules_are_refused(monkeypatch):
    setup(monkeypatch, [dict(d) for d in READY])
    for rule in (S.Rule(platforms=["windows"]), S.Rule(users=["ghost"]), S.Rule(min_app_version="1.x"),
                 S.Rule(min_app_version="1.5", max_app_version="1.4"), S.Rule()):
        with pytest.raises(HTTPException) as e:
            asyncio.run(S.set_rules("neet", "payments", S.Rules(rules=[rule]), None, SESSION))
        assert e.value.status_code == 400
    with pytest.raises(HTTPException):
        asyncio.run(S.set_rules("neet", "no_such_switch", S.Rules(rules=[]), None, SESSION))
