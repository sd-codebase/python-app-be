import asyncio
from datetime import datetime, timedelta

import pytest
from fastapi import HTTPException
from starlette.requests import Request

from app.routes import performance as P


class Coll:
    def __init__(self):
        self.docs = []

    async def create_index(self, *a, **k):
        return None

    async def insert_one(self, d):
        self.docs.append(d)

    async def find_one(self, q, proj=None):
        for d in self.docs:
            if all(d.get(k) == v for k, v in q.items() if not isinstance(v, dict)):
                return d
        return None

    async def update_one(self, q, upd):
        for d in self.docs:
            if all(d.get(k) == v for k, v in q.items()):
                d.update(upd["$set"])

    async def find_one_and_update(self, q, upd):
        for d in self.docs:
            ok = all((d.get(k) == v) for k, v in q.items() if not isinstance(v, dict))
            if ok and d["used_at"] is None and d["expires_at"] > q["expires_at"]["$gt"]:
                d.update(upd["$set"])
                return d
        return None


class DB:
    def __init__(self, published=True):
        self.performance_links = Coll()
        self.performance_ai = Coll()
        self.users = Coll()
        self.users.docs.append({"id": "u1", "role": "student", "is_active": True, "is_verified": True})
        if published:
            self.performance_ai.docs.append({"user_id": "u1", "published": {"tips": ["x"], "published_at": "t1"}})


def req():
    r = Request({"type": "http", "method": "POST", "headers": [], "query_string": b"", "path": "/", "client": ("1.1.1.1", 1)})
    return r


@pytest.fixture
def setup(monkeypatch):
    def make(published=True, flags=True):
        db = DB(published)

        async def flag(db_, key, user, v=None, p=None):
            return flags

        monkeypatch.setattr(P, "get_database", lambda: db)
        monkeypatch.setattr(P, "flag_on", flag)
        return db

    return make


def run(coro):
    return asyncio.run(coro)


def test_link_refused_until_insights_published(setup):
    setup(published=False)
    with pytest.raises(HTTPException) as e:
        run(P.create_web_link.__wrapped__(req(), {"id": "u1"}))
    assert e.value.status_code == 403


def test_link_works_once_and_only_for_that_course(setup):
    db = setup()
    out = run(P.create_web_link.__wrapped__(req(), {"id": "u1"}))
    token = out.data["token"]
    assert db.performance_links.docs[0]["token_hash"] != token  # only the hash is stored
    ok = run(P.exchange_web_link.__wrapped__(req(), P.ExchangeBody(token=token)))
    assert ok.data["access_token"]
    with pytest.raises(HTTPException):  # second use
        run(P.exchange_web_link.__wrapped__(req(), P.ExchangeBody(token=token)))
    other = setup()  # another course's database knows nothing about this token
    with pytest.raises(HTTPException):
        run(P.exchange_web_link.__wrapped__(req(), P.ExchangeBody(token=token)))
    assert other.performance_links.docs == []


def test_expired_link_is_refused(setup):
    db = setup()
    token = run(P.create_web_link.__wrapped__(req(), {"id": "u1"})).data["token"]
    db.performance_links.docs[0]["expires_at"] = datetime.utcnow() - timedelta(seconds=1)
    with pytest.raises(HTTPException):
        run(P.exchange_web_link.__wrapped__(req(), P.ExchangeBody(token=token)))


def test_report_key_is_persistent_replaced_on_republish_and_bound_to_the_student(setup):
    db = setup()
    user = {"id": "u1"}
    a = asyncio.run(P.create_web_link.__wrapped__(req(), user))
    b = asyncio.run(P.create_web_link.__wrapped__(req(), user))
    key = a.data["key"]
    assert b.data["key"] == key  # same report, same key, every time

    ok = asyncio.run(P.verify_report_key.__wrapped__(req(), P.ReportKeyBody(key=key), user))
    assert ok.data["ok"]
    with pytest.raises(HTTPException) as e:  # another student cannot use this key
        asyncio.run(P.verify_report_key.__wrapped__(req(), P.ReportKeyBody(key=key), {"id": "u2"}))
    assert e.value.status_code == 403

    db.performance_ai.docs[0]["published"] = {"tips": ["y"], "published_at": "t2"}  # admin publishes a new report
    with pytest.raises(HTTPException):  # old link stops working
        asyncio.run(P.verify_report_key.__wrapped__(req(), P.ReportKeyBody(key=key), user))
    new = asyncio.run(P.create_web_link.__wrapped__(req(), user)).data["key"]
    assert new != key
    assert asyncio.run(P.verify_report_key.__wrapped__(req(), P.ReportKeyBody(key=new), user)).data["ok"]
