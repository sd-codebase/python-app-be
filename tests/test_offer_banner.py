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
from app.dependencies import require_admin

db = AsyncMongoMockClient()["test"]
ob.get_database = lambda: db
main.app.router.lifespan_context = None
current = {"role": "admin"}


def admin_only():
    if current["role"] != "admin":
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Admin access required")
    return {"id": "a1", "role": "admin"}


main.app.dependency_overrides[require_admin] = admin_only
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

        current["role"] = "user"
        for call in (c.get("/api/admin/offer-banner"), c.put("/api/admin/offer-banner", json={"enabled": True}), c.post("/api/admin/offer-banner/show-again")):
            check((await call).status_code == 403, "admin calls refused for non-admins")
        current["role"] = "admin"

        r = await c.put("/api/admin/offer-banner", json={"enabled": True, "content": CONTENT})
        check(r.status_code == 200 and r.json()["data"]["version"] == 1, "save keeps version 1")
        r = await c.put("/api/admin/offer-banner", json={"enabled": True, "content": {**CONTENT, "headline": "Welcome"}})
        check(r.json()["data"]["version"] == 1 and r.json()["data"]["content"]["headline"] == "Welcome", "editing text does not raise the version")

        r = await c.get("/api/public/offer-banner")
        check(r.json()["data"]["content"]["items"][0]["title"] == "Full-length mock tests", "public read returns saved text")

        r = await c.post("/api/admin/offer-banner/show-again")
        check(r.json()["data"]["version"] == 2 and r.json()["data"]["bumped_at"], "show again raises the version")
        rs = await asyncio.gather(*[c.post("/api/admin/offer-banner/show-again") for _ in range(5)])
        check(sorted(x.json()["data"]["version"] for x in rs) == [3, 4, 5, 6, 7], "simultaneous show-again calls each get their own version")
        r = await c.put("/api/admin/offer-banner", json={"enabled": True, "content": CONTENT})
        check(r.json()["data"]["version"] == 7, "save after bumps keeps the version")

        r = await c.put("/api/admin/offer-banner", json={"enabled": False, "content": CONTENT})
        check((await c.get("/api/public/offer-banner")).json()["data"]["enabled"] is False, "switching off is visible to the apps")

        bad = [
            {**CONTENT, "headline": "x" * 41}, {**CONTENT, "headline": "<b>Hi</b>"},
            {**CONTENT, "items": []}, {**CONTENT, "items": CONTENT["items"] * 6},
            {**CONTENT, "items": [{"icon": "file", "title": "See https://x.com"}]},
            {**CONTENT, "items": [{"icon": "nope", "title": "Ok"}]},
            {**CONTENT, "chips": ["a"] * 7}, {**CONTENT, "chips": ["c" * 25]},
        ]
        for b in bad:
            check((await c.put("/api/admin/offer-banner", json={"enabled": True, "content": b})).status_code == 422, "invalid content rejected")

        r = await c.put("/api/admin/offer-banner", json={"enabled": True, "content": None})
        check(r.json()["data"]["content"] is None, "content can be cleared to use the bundled banner")


asyncio.run(run())
print(f"all {ok} checks passed")
