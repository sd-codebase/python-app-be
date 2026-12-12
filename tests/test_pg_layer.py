"""The PostgreSQL layer must behave like Mongo for every query form the routes use,
and must never show one app's rows to another.

    docker compose run --rm api python -m pytest tests/test_pg_layer.py
"""
import asyncio
import asyncpg
import os
from datetime import datetime

import pytest
from mongomock_motor import AsyncMongoMockClient
from pymongo import ReturnDocument
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.pg.database import create_database
from app.tenant import NoTenant, use_app

URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="needs DATABASE_URL")

T = lambda n: datetime(2026, 1, n, 10, 0, 0, 123000)
DOCS = [
    {"id": "a", "n": 3, "name": "Alpha", "tag": "x", "at": T(3), "flag": True, "user_id": None},
    {"id": "b", "n": 1, "name": "beta", "tag": "y", "at": T(1), "flag": False, "user_id": "u1"},
    {"id": "c", "n": 2, "name": "Gamma (1)", "at": T(2), "user_id": "u2", "props": {"phone": "99"}},
    {"id": "d", "n": 10, "name": "delta", "tag": None, "at": T(4), "replies": [{"q": 1, "z": 2}]},
]

FILTERS = [
    {}, {"id": "a"}, {"tag": None}, {"tag": {"$ne": None}}, {"tag": {"$ne": "x"}},
    {"tag": {"$in": ["x", "y"]}}, {"tag": {"$in": ["x", None]}}, {"tag": {"$nin": ["x", ""]}},
    {"flag": {"$ne": False}}, {"flag": True}, {"n": {"$gt": 1, "$lt": 10}}, {"n": {"$gte": 3}},
    {"at": {"$lte": T(2)}}, {"at": {"$gt": T(2)}}, {"name": {"$regex": "^a", "$options": "i"}},
    {"name": {"$regex": r"\(1\)"}}, {"$or": [{"id": "a"}, {"n": 1}]}, {"props.phone": "99"},
    {"id": {"$in": []}}, {"id": {"$in": ["c", "zz"]}, "n": 2}, {"missing": {"$exists": False}},
    {"$or": [{"user_id": None}, {"tag": "y"}]},
]
PROJECTIONS = [None, {"_id": 0}, {"_id": 0, "id": 1, "n": 1}, {"_id": 0, "name": 0},
               {"_id": 0, "replies.q": 1}]
SORTS = [[("n", 1)], [("n", -1)], [("tag", 1), ("n", -1)], [("tag", -1)], [("at", -1)], [("name", 1)]]


def run(test):
    async def go():
        db = await create_database(URL)
        mongo = AsyncMongoMockClient()["t"]
        try:
            with use_app("police-bharti"):
                await db.support_tickets.delete_many({})
                await db.users.delete_many({})
                await db.support_limits.delete_many({})
                await db.activity_logs.delete_many({})
            with use_app("neet"):
                await db.support_tickets.delete_many({})
            for app in ("mpsc-gs", "police-bharti"):
                with use_app(app):
                    await db.chapters.delete_many({"id": "chapter-1"})
            await test(db, mongo)
        finally:
            await db.pool.close()
    asyncio.run(go())


def clean(docs):
    return [{k: v for k, v in d.items() if k != "_id"} for d in docs]


async def both(db, mongo):
    for d in DOCS:
        await db.support_tickets.insert_one(dict(d))
        await mongo.support_tickets.insert_one(dict(d))


def test_reads_match_mongo():
    async def t(db, mongo):
        with use_app("police-bharti"):
            await both(db, mongo)
            for f in FILTERS:
                got = clean(await db.support_tickets.find(f).to_list(length=None))
                want = clean(await mongo.support_tickets.find(f).to_list(length=None))
                assert got == want, f
                assert await db.support_tickets.count_documents(f) == len(want), f
            for p in PROJECTIONS:
                got = await db.support_tickets.find({}, p).to_list(length=None)
                want = await mongo.support_tickets.find({}, p).to_list(length=None)
                assert clean(got) == clean(want), p
            for s in SORTS:
                got = [d["id"] for d in await db.support_tickets.find({}).sort(s).to_list(length=None)]
                want = [d["id"] for d in await mongo.support_tickets.find({}).sort(s).to_list(length=None)]
                assert got == want, s
            got = clean(await db.support_tickets.find({}).sort("n", 1).skip(1).limit(2).to_list(length=None))
            assert [d["id"] for d in got] == ["c", "a"]
            one = await db.support_tickets.find_one({}, {"_id": 0}, sort=[("n", -1)])
            assert one["id"] == "d" and one["at"] == T(4)
            assert sorted(await db.support_tickets.distinct("n", {})) == [1, 2, 3, 10]
    run(t)


def test_writes_match_mongo():
    async def t(db, mongo):
        with use_app("police-bharti"):
            await both(db, mongo)
            steps = [
                ("update_one", ({"id": "a"}, {"$set": {"n": 5, "at": T(9)}}), {}),
                ("update_one", ({"id": "a"}, {"$inc": {"n": 2}}), {}),
                ("update_one", ({"id": "d"}, {"$push": {"replies": {"q": 2}}}), {}),
                ("update_one", ({"id": "b"}, {"$addToSet": {"users": "u1"}}), {}),
                ("update_one", ({"id": "b"}, {"$addToSet": {"users": "u1"}}), {}),
                ("update_one", ({"id": "zz"}, {"$set": {"n": 1}}), {}),
                ("update_one", ({"id": "new"}, {"$set": {"n": 7}, "$setOnInsert": {"first": True}}), {"upsert": True}),
                ("update_one", ({"id": "new"}, {"$setOnInsert": {"first": False}}), {"upsert": True}),
                ("update_many", ({"tag": {"$ne": "x"}}, {"$set": {"seen": True}}), {}),
            ]
            for name, args, kw in steps:
                got = await getattr(db.support_tickets, name)(*args, **kw)
                want = await getattr(mongo.support_tickets, name)(*args, **kw)
                assert (got.matched_count, got.modified_count) == (want.matched_count, want.modified_count), (name, args)
            after = await db.support_tickets.find_one_and_update(
                {"id": "c"}, {"$inc": {"n": 1}}, projection={"_id": 0}, return_document=ReturnDocument.AFTER)
            await mongo.support_tickets.update_one({"id": "c"}, {"$inc": {"n": 1}})
            assert after["n"] == 3
            assert (await db.support_tickets.delete_one({"tag": "y"})).deleted_count == 1
            await mongo.support_tickets.delete_one({"tag": "y"})
            assert clean(await db.support_tickets.find({}).to_list(None)) == clean(
                await mongo.support_tickets.find({}).to_list(None))
    run(t)


def test_duplicates_raise_like_mongo():
    async def t(db, mongo):
        with use_app("police-bharti"):
            await db.support_limits.insert_one({"user_id": "u", "last_at": T(5)})
            with pytest.raises(DuplicateKeyError):
                await db.support_limits.insert_one({"user_id": "u"})
            # the conditional upsert that guards "one ticket per day"
            with pytest.raises(DuplicateKeyError):
                await db.support_limits.update_one(
                    {"user_id": "u", "last_at": {"$lte": T(1)}}, {"$set": {"last_at": T(6)}}, upsert=True)
            with pytest.raises(BulkWriteError) as e:
                await db.activity_logs.insert_many(
                    [{"event_id": "1"}, {"event_id": "1"}, {"event_id": "2"}], ordered=False)
            assert [w["code"] for w in e.value.details["writeErrors"]] == [11000]
            assert await db.activity_logs.count_documents({}) == 2
    run(t)


def test_apps_cannot_see_each_other():
    async def t(db, mongo):
        with use_app("police-bharti"):
            await db.support_tickets.insert_one({"id": "a", "secret": 1})
        with use_app("neet"):
            assert await db.support_tickets.find({}).to_list(None) == []
            assert await db.support_tickets.find_one({"id": "a"}) is None
            assert (await db.support_tickets.update_many({}, {"$set": {"secret": 2}})).matched_count == 0
            assert (await db.support_tickets.delete_many({})).deleted_count == 0
            await db.support_tickets.insert_one({"id": "a"})  # same id is fine in another app
            # row level security holds even if a query forgets the app filter
            async with db.transaction() as conn:
                assert await conn.fetchval("SELECT count(*) FROM support_tickets") == 1
                with pytest.raises(Exception):
                    await conn.execute(
                        "INSERT INTO support_tickets (app_id, doc) VALUES ('police-bharti', '{}')")
        with pytest.raises(NoTenant):
            await db.support_tickets.find_one({})
        with use_app("police-bharti"):
            assert (await db.support_tickets.find_one({"id": "a"}))["secret"] == 1
    run(t)


def test_aggregations_match_mongo():
    async def t(db, mongo):
        with use_app("police-bharti"):
            rows = [{"id": str(i), "u": f"u{i % 3}", "s": "open" if i % 2 else "done", "score": i,
                     "at": T(1 + i), "flag": i % 4 == 0} for i in range(12)]
            for d in rows:
                await db.support_tickets.insert_one(dict(d))
                await mongo.support_tickets.insert_one(dict(d))
            pipelines = [
                [{"$match": {"s": "open"}}, {"$group": {
                    "_id": "$u", "n": {"$sum": 1}, "best": {"$max": "$score"}, "low": {"$min": "$at"},
                    "done": {"$sum": {"$cond": [{"$eq": ["$s", "done"]}, 1, 0]}},
                    "flags": {"$sum": {"$cond": ["$flag", 1, 0]}}}}, {"$sort": {"_id": 1}}],
                [{"$group": {"_id": {"q": "$u", "s": "$s"}}}, {"$group": {"_id": "$_id.s", "n": {"$sum": 1}}},
                 {"$sort": {"_id": 1}}],
                [{"$match": {}}, {"$sort": {"at": 1}}, {"$group": {
                    "_id": "$u", "last": {"$last": "$score"}, "first": {"$first": "$score"},
                    "all": {"$push": {"id": "$id", "s": "$s"}}}}, {"$sort": {"last": -1}},
                 {"$facet": {"items": [{"$skip": 1}, {"$limit": 1}], "total": [{"$count": "count"}]}}],
            ]
            for p in pipelines:
                got = await db.support_tickets.aggregate(p).to_list(None)
                want = await mongo.support_tickets.aggregate(p).to_list(None)
                assert got == want, p
    run(t)


def test_mixed_date_types_sort_and_compare_like_mongo():
    """Older records hold dates as text, newer ones as real dates."""
    async def t(db, mongo):
        with use_app("neet"):
            docs = [{"id": "text", "at": "2026-11-26T09:19:22Z"}, {"id": "date", "at": T(1)},
                    {"id": "late", "at": T(5)}, {"id": "none"}, {"id": "num", "at": 7}]
            for target in (db, mongo):
                await target.support_tickets.insert_many([dict(d) for d in docs])
            for direction in (1, -1):
                got = [d["id"] for d in await db.support_tickets.find({}).sort("at", direction).to_list(None)]
                want = [d["id"] for d in await mongo.support_tickets.find({}).sort("at", direction).to_list(None)]
                assert got == want, direction
            for f in ({"at": {"$gte": T(1)}}, {"at": {"$lt": T(3)}}, {"at": {"$gt": "2000"}}):
                got = sorted([d["id"] for d in await db.support_tickets.find(f).to_list(None)])
                want = sorted([d["id"] for d in await mongo.support_tickets.find(f).to_list(None)])
                assert got == want, f
    run(t)


def test_same_chapter_id_stays_separate_per_app():
    """MPSC and Police Bharti reuse chapter ids; each must only see its own."""
    async def t(db, mongo):
        for app, name in (("mpsc-gs", "MPSC history"), ("police-bharti", "Police history")):
            with use_app(app):
                await db.chapters.insert_one({"id": "chapter-1", "name": name})
        for app, name in (("mpsc-gs", "MPSC history"), ("police-bharti", "Police history")):
            with use_app(app):
                found = await db.chapters.find({"id": "chapter-1"}).to_list(None)
                assert [c["name"] for c in found] == [name]
    run(t)


def test_question_selection_fields_follow_content_changes():
    """Selection reads a small copy on the placement; it must track both halves of a question."""
    async def t(db, mongo):
        admin = await asyncpg.connect(os.environ["ADMIN_DATABASE_URL"])
        try:
            uid = await admin.fetchval(
                "INSERT INTO questions (content_hash, content) VALUES ('t1', $1::jsonb) RETURNING uid",
                '{"question": "long text", "answer": "a", "level": 2}')
            await admin.execute(
                "INSERT INTO placements (app_id, id, question_uid, course_id, meta) VALUES ('neet', 'q1', $1, 'c', $2::jsonb)",
                uid, '{"id": "q1", "course_id": "c", "topic_id": "t"}')
            fields = {"_id": 0, "id": 1, "answer": 1, "level": 1, "topic_id": 1}
            with use_app("neet"):
                got = await db.questions.find({"course_id": "c", "is_active": {"$ne": False}}, fields).to_list(None)
                assert got == [{"id": "q1", "answer": "a", "level": 2, "topic_id": "t"}]
                await admin.execute("UPDATE questions SET content = jsonb_set(content, '{answer}', '\"b\"') WHERE uid = $1", uid)
                got = await db.questions.find({"course_id": "c"}, fields).to_list(None)
                assert got[0]["answer"] == "b"
                assert (await db.questions.find_one({"id": "q1"}))["question"] == "long text"
        finally:
            await admin.close()
    run(t)
