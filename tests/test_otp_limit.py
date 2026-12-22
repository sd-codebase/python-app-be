"""Wrong-OTP limit and login on the syllabus APIs, in-memory Mongo.  Run:  python -m tests.test_otp_limit"""
import asyncio
import sys

try:
    import httpx
    from mongomock_motor import AsyncMongoMockClient
except ImportError:
    print("skipped: pip install mongomock-motor httpx to run this test")
    sys.exit(0)

import app.main as main
import app.routes.auth as auth
import app.dependencies as deps
from app.utils.security import create_access_token

db = AsyncMongoMockClient()["test"]
auth.get_database = lambda: db
deps.get_database = lambda: db
import app.routes.courses, app.routes.subjects, app.routes.chapters, app.routes.topics
for m in (app.routes.courses, app.routes.subjects, app.routes.chapters, app.routes.topics):
    m.get_database = lambda: db
main.app.router.lifespan_context = None
main.app.state.limiter.enabled = False  # the per-minute limits are not what is tested here
sent = []


async def fake_send(phone, otp):
    sent.append(otp)
    return True


auth.send_whatsapp_otp = fake_send
ok = 0


def check(cond, label):
    global ok
    if not cond:
        raise AssertionError(label)
    ok += 1
    print("  ok -", label)


PHONE = "9876543210"


async def run():
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        async def request_otp():
            await c.post("/api/auth/send-whatsapp-otp", json={"phone": PHONE})
            return sent[-1]

        async def verify(otp):
            return await c.post("/api/auth/verify-whatsapp-otp", json={"phone": PHONE, "otp": otp})

        otp = await request_otp()
        wrong = "000000" if otp != "000000" else "111111"
        codes = [(await verify(wrong)).status_code for _ in range(5)]
        check(codes == [400, 400, 400, 400, 429], f"4 wrong tries answer 'invalid', the 5th cancels the OTP (got {codes})")
        r = await verify(otp)
        check(r.status_code in (400, 429), "the right OTP no longer works after the cancel")
        check((await db.users.find_one({"whatsapp_number": PHONE}))["otp_code"] is None, "cancelled OTP is cleared")

        otp = await request_otp()
        check((await db.users.find_one({"whatsapp_number": PHONE}))["otp_attempts"] == 0, "new OTP starts the count again")
        for _ in range(4):
            await verify(wrong)
        r = await verify(otp)
        check(r.status_code == 200 and r.json()["data"]["is_new_user"] is True, "right OTP after 4 wrong tries still works")
        check((await db.users.find_one({"whatsapp_number": PHONE}))["otp_attempts"] == 0, "success clears the count")

        # 40 guesses sent at the same moment: at most 5 are looked at
        otp = await request_otp()
        rs = await asyncio.gather(*[verify(wrong) for _ in range(40)])
        n400 = sum(1 for x in rs if x.status_code == 400)
        check(n400 <= 5 and sum(1 for x in rs if x.status_code == 429) >= 35, f"40 simultaneous guesses: only {n400} counted as tries")
        r = await verify(otp)
        check(r.status_code == 429 or r.status_code == 400, "the right OTP is refused after a flood of guesses")

        # syllabus APIs
        for path in ("/api/courses/", "/api/courses/x", "/api/subjects/", "/api/subjects/x", "/api/chapters/", "/api/chapters/x", "/api/topics/"):
            check((await c.get(path)).status_code in (401, 403), f"{path} needs a login")
        r = await c.get("/api/topics/x")
        check(r.status_code == 404, "single topic is still open (404 = not found, not 'log in')")
        await db.users.insert_one({"id": "u1", "is_active": True, "is_verified": True, "role": "user"})
        token = create_access_token("u1", "user")
        h = {"Authorization": f"Bearer {token}"}
        for path in ("/api/courses/", "/api/subjects/", "/api/chapters/", "/api/topics/"):
            check((await c.get(path, headers=h)).status_code == 200, f"{path} works with a login")
        check((await c.post("/api/auth/anonymous")).status_code in (404, 405), "guest login is gone")


asyncio.run(run())
print(f"all {ok} checks passed")
