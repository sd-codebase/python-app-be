"""End-to-end test of the support-ticket endpoints against an in-memory Mongo.

Needs mongomock-motor and httpx (dev-only).  Run:  python -m tests.test_support_tickets
Skips (exit 0) when they are not installed.
"""
import asyncio
import sys
from datetime import datetime, timedelta

try:
    import httpx
    from mongomock_motor import AsyncMongoMockClient
except ImportError:
    print("skipped: pip install mongomock-motor httpx to run this test")
    sys.exit(0)

import app.main as main
import app.routes.support_tickets as st
from app.dependencies import get_current_active_user, require_admin

db = AsyncMongoMockClient()["test"]
st.get_database = lambda: db
main.app.router.lifespan_context = None

U1 = {"id": "u1", "full_name": "Student One", "whatsapp_number": "9876543210", "role": "user"}
U2 = {"id": "u2", "full_name": "Student Two", "whatsapp_number": "9123456780", "role": "user"}
ADMIN = {"id": "a1", "full_name": "Admin", "role": "admin"}
current = {"user": U1}
main.app.dependency_overrides[get_current_active_user] = lambda: current["user"]


def admin_only():
    if current["user"]["role"] != "admin":
        from fastapi import HTTPException
        raise HTTPException(status_code=403, detail="Admin access required")
    return current["user"]


main.app.dependency_overrides[require_admin] = admin_only
ok = 0


def check(cond, label):
    global ok
    if not cond:
        raise AssertionError(label)
    ok += 1
    print("  ok -", label)


BODY = {"subject": "  Payment   not showing ", "message": "I paid but premium is not active.", "platform": "android", "app": "NEET", "app_version": "1.2.3"}


async def main_test():
    await db.support_limits.create_index("user_id", unique=True)
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        r = await c.post("/api/support/tickets", json={**BODY, "subject": "x" * 31})
        check(r.status_code == 422 and "up to 30" in r.text, "subject over 30 rejected")
        r = await c.post("/api/support/tickets", json={**BODY, "message": "y" * 201})
        check(r.status_code == 422 and "up to 200" in r.text, "message over 200 rejected")
        r = await c.post("/api/support/tickets", json={**BODY, "message": "   "})
        check(r.status_code == 422, "blank message rejected")
        r = await c.post("/api/support/tickets", json={**BODY, "platform": "windows"})
        check(r.status_code == 422, "unknown platform rejected")

        r = await c.get("/api/support/tickets")
        check(r.json()["data"]["can_create"] is True and r.json()["data"]["tickets"] == [], "empty list, can create")

        r = await c.post("/api/support/tickets", json=BODY)
        t = r.json()["data"]
        check(r.status_code == 201 and t["subject"] == "Payment not showing", "ticket created, subject tidied")
        check(t["status"] == "awaiting_reply", "starts awaiting reply")
        stored = await db.support_tickets.find_one({"id": t["id"]})
        check(stored["user_id"] == "u1" and stored["whatsapp_number"] == "9876543210" and stored["platform"] == "android"
              and stored["user_name"] == "Student One", "stores user id, WhatsApp number, name and platform from the server")

        r = await c.post("/api/support/tickets", json=BODY)
        check(r.status_code == 429 and "next request after" in r.json()["detail"], "second ticket within 24h blocked")
        r = await c.get("/api/support/tickets")
        d = r.json()["data"]
        check(d["can_create"] is False and d["next_allowed_at"] is not None, "list says when next is allowed")

        current["user"] = U2
        r = await c.post("/api/support/tickets", json=BODY)
        check(r.status_code == 201, "another user is not blocked")
        r = await c.get("/api/support/tickets")
        check(len(r.json()["data"]["tickets"]) == 1, "users only see their own tickets")
        r = await c.get("/api/admin/support/tickets")
        check(r.status_code == 403, "student cannot use admin list")

        current["user"] = ADMIN
        r = await c.get("/api/admin/support/counts")
        check(r.json()["data"] == {"awaiting_reply": 2, "replied": 0, "closed": 0}, "counts")
        r = await c.get("/api/admin/support/tickets", params={"q": "9876"})
        check(r.json()["data"]["total"] == 1 and r.json()["data"]["items"][0]["whatsapp_number"] == "9876543210", "search by WhatsApp number")
        r = await c.post(f"/api/admin/support/tickets/{t['id']}/reply", json={"message": "Please re-login and check."})
        check(r.status_code == 200 and r.json()["data"]["status"] == "replied", "reply sets status replied")
        r = await c.post(f"/api/admin/support/tickets/{t['id']}/reply", json={"message": "z" * 501})
        check(r.status_code == 422, "reply over 500 rejected")

        current["user"] = U1
        r = await c.get("/api/support/unread")
        check(r.json()["data"]["unread_count"] == 1, "user has 1 unread reply")
        r = await c.get("/api/support/tickets")
        tk = r.json()["data"]["tickets"][0]
        check(tk["replies"][0]["author_name"] == "Support team" and "author_id" not in tk["replies"][0], "reply shown as Support team, admin id hidden")
        await c.post(f"/api/support/tickets/{t['id']}/read")
        r = await c.get("/api/support/unread")
        check(r.json()["data"]["unread_count"] == 0, "read clears the dot")
        r = await c.post("/api/support/tickets/nope/read")
        check(r.status_code == 404, "read on unknown ticket 404")

        current["user"] = ADMIN
        r = await c.patch(f"/api/admin/support/tickets/{t['id']}/status", json={"status": "closed"})
        check(r.json()["data"]["status"] == "closed", "close")
        r = await c.patch(f"/api/admin/support/tickets/{t['id']}/status", json={"status": "open"})
        check(r.json()["data"]["status"] == "replied", "reopen goes back to replied")
        r = await c.get("/api/admin/support/users/u1/tickets")
        check(r.json()["data"]["total"] == 1, "admin sees a user's tickets")

        # 24h window passes -> can send again
        await db.support_tickets.update_one({"id": t["id"]}, {"$set": {"created_at": datetime.utcnow() - timedelta(hours=25)}})
        await db.support_limits.update_one({"user_id": "u1"}, {"$set": {"last_at": datetime.utcnow() - timedelta(hours=25)}})
        current["user"] = U1
        r = await c.post("/api/support/tickets", json=BODY)
        check(r.status_code == 201, "can send again after 24h")

        # Two requests at the same instant from a user who is free to send: only one ticket is created
        await db.support_tickets.delete_many({"user_id": "u1"})
        await db.support_limits.delete_many({"user_id": "u1"})
        rs = await asyncio.gather(*[c.post("/api/support/tickets", json=BODY) for _ in range(5)])
        codes = sorted(x.status_code for x in rs)
        check(codes.count(201) == 1 and codes.count(429) == 4, f"5 simultaneous requests -> one ticket (got {codes})")
        check(await db.support_tickets.count_documents({"user_id": "u1"}) == 1, "only one ticket saved")

    print(f"\n{ok} checks passed")


asyncio.run(main_test())
