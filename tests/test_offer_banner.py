"""Offer banner endpoints against an in-memory Mongo.  Run:  python -m tests.test_offer_banner"""
import asyncio
import sys

try:
    import httpx
    from mongomock_motor import AsyncMongoMockClient
except ImportError:
    print("skipped: pip install mongomock-motor httpx to run this test")
    sys.exit(0)

import app.main as main
import app.routes.offer_banner as ob

db = AsyncMongoMockClient()["test"]
ob.get_database = lambda: db
main.app.router.lifespan_context = None


ok = 0


def check(cond, label):
    global ok
    if not cond:
        raise AssertionError(label)
    ok += 1
    print("  ok -", label)


CONTENT = {
    "headline": "What you get in NEET", "count_text": "1,65,000", "count_label": "practice questions",
    "solutions_title": "Our solutions", "solutions_text": "One clear format, on every question",
    "items": [{"icon": "file", "title": "Full-length mock tests", "subtitle": "Real exam pattern"}],
    "chips": ["Resume tests", "Help & support"],
}


async def run():
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.get("/api/public/offer-banner")
        d = r.json()["data"]
        check(r.status_code == 200 and d == {"enabled": True, "version": 1, "content": None}, "public read works with no login, default state")

        await db.offer_banner.insert_one({"_id": "banner", "enabled": True, "version": 2, "content": CONTENT})
        d = (await c.get("/api/public/offer-banner")).json()["data"]
        check(d["version"] == 2 and d["content"]["items"][0]["title"] == "Full-length mock tests", "public read returns saved text")

        await db.offer_banner.update_one({"_id": "banner"}, {"$set": {"enabled": False}})
        check((await c.get("/api/public/offer-banner")).json()["data"]["enabled"] is False, "switching off is visible to the apps")


asyncio.run(run())
print(f"all {ok} checks passed")
