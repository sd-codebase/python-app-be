"""Login OTP by SMS (Fast2SMS faked), in-memory Mongo.  Run:  python -m tests.test_sms_otp"""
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
import app.routes.auth as auth
import app.dependencies as deps
import app.utils.sms as sms
from app.config import settings

db = AsyncMongoMockClient()["test"]
auth.get_database = lambda: db
deps.get_database = lambda: db
main.app.router.lifespan_context = None
main.app.state.limiter.enabled = False

ok = 0


def check(cond, label):
    global ok
    if not cond:
        raise AssertionError(label)
    ok += 1
    print("  ok -", label)


# ---------- send_sms_otp against a faked Fast2SMS ----------
calls = []


class FakeClient:
    reply = (200, {"return": True, "request_id": "abc", "message": ["Message sent successfully"]})
    error = None

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, params=None, headers=None, timeout=None):
        calls.append({"url": url, "params": params, "headers": headers, "timeout": timeout})
        if FakeClient.error:
            raise FakeClient.error
        code, body = FakeClient.reply
        return httpx.Response(code, json=body, request=httpx.Request("GET", url))


async def unit():
    real_client = sms.httpx.AsyncClient
    sms.httpx.AsyncClient = FakeClient
    old = (settings.notification_mode, settings.whatsapp_app_name, settings.whatsapp_contact_number)
    settings.notification_mode = "production"
    conf = {"api_key": "test-key", "sender_id": "TSTEXA", "message_id": "240265"}
    settings.whatsapp_app_name, settings.whatsapp_contact_number = "JEE Advanced", "+91-9000000000"
    try:
        check(await sms.send_sms_otp("919876543210", "123456", conf) is True, "Fast2SMS 'return: true' counts as sent")
        c = calls[-1]
        check(c["url"] == "https://www.fast2sms.com/dev/bulkV2", "DLT endpoint")
        check(c["headers"] == {"Authorization": "test-key"}, "key goes in the Authorization header")
        check("test-key" not in str(c["params"]), "key is not in the URL")
        check(c["params"]["numbers"] == "9876543210", "10-digit number, 91 dropped")
        check(c["params"]["route"] == "dlt" and c["params"]["sender_id"] == "TSTEXA" and c["params"]["message"] == "240265", "route, sender, template id")
        check(c["params"]["variables_values"] == "123456|JEE Advanced|10 Minutes|+91-9000000000", "4 values in template order, pipe-separated")
        check(c["timeout"] == 15, "15 s timeout")

        FakeClient.reply = (400, {"return": False, "status_code": 416, "message": "You don't have sufficient wallet balance"})
        check(await sms.send_sms_otp("9876543210", "1", conf) is False, "error reply (low wallet) = not sent")
        FakeClient.reply = (200, {"return": False})
        check(await sms.send_sms_otp("9876543210", "1", conf) is False, "200 without return:true = not sent")
        FakeClient.error = httpx.ReadTimeout("slow")
        check(await sms.send_sms_otp("9876543210", "1", conf) is False, "timeout = not sent, no exception")
        FakeClient.error = None

        n = len(calls)
        check(await sms.send_sms_otp("9876543210", "1", {**conf, "api_key": ""}) is False and len(calls) == n, "no key in the database = nothing sent")

        await db.feature_flags.insert_many([
            {"key": "server_fast2sms_api_key", "type": "string", "value": "db-key"},
            {"key": "server_fast2sms_sender_id", "type": "string", "value": "TSTEXA"},
            {"key": "server_fast2sms_message_id", "type": "string", "value": "240265"},
        ])
        check(await sms.load_sms_config(db) == {"api_key": "db-key", "sender_id": "TSTEXA", "message_id": "240265"}, "config is read from the database")
        from app.utils.feature_flags import evaluate_values
        flags = [f async for f in db.feature_flags.find({}, {"_id": 0})]
        check(not any(k.startswith("server_") for k in evaluate_values(flags, "u1", None, None)), "server_* settings are never sent to the apps")
    finally:
        sms.httpx.AsyncClient = real_client
        settings.notification_mode, settings.whatsapp_app_name, settings.whatsapp_contact_number = old


# ---------- the login endpoint ----------
wa_ok, sms_ok = [True], [True]
wa_sent, sms_sent = [], []


async def fake_wa(phone, otp):
    wa_sent.append(phone)
    return wa_ok[0]


async def fake_sms(phone, otp, config=None):
    sms_sent.append(phone)
    return sms_ok[0]


auth.send_whatsapp_otp = fake_wa
auth.send_sms_otp = fake_sms


async def route():
    transport = httpx.ASGITransport(app=main.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        async def ask(phone):
            return await c.post("/api/auth/send-whatsapp-otp", json={"phone": phone})

        r = await ask("9876500001")
        check(r.status_code == 200 and len(wa_sent) == 1 and not sms_sent, "flag missing: WhatsApp only")

        await db.feature_flags.insert_one({"key": "sms_otp", "enabled": False})
        await ask("9876500001")
        check(not sms_sent, "flag off: no SMS")

        await db.feature_flags.update_one({"key": "sms_otp"}, {"$set": {"enabled": True}})
        await db.users.update_one({"whatsapp_number": "9876500001"}, {"$set": {"sms_otp_sent_at": None}})
        r = await ask("9876500002")
        check(r.status_code == 200 and sms_sent == ["9876500002"] and wa_sent[-1] == "919876500002", "flag on: new user gets WhatsApp and SMS")

        r = await ask("9876500002")
        check(sms_sent.count("9876500002") == 1 and r.status_code == 200, "second request within 60 s: WhatsApp only")
        await db.users.update_one({"whatsapp_number": "9876500002"}, {"$set": {"sms_otp_sent_at": datetime.utcnow() - timedelta(seconds=61)}})
        await ask("9876500002")
        check(sms_sent.count("9876500002") == 2, "after 60 s: SMS again (no daily cap)")

        rs = await asyncio.gather(*[ask("9876500003") for _ in range(5)])
        check(all(x.status_code == 200 for x in rs), "5 requests at once all answer 200")
        check(sms_sent.count("9876500003") <= 1, f"5 requests at once: at most 1 SMS (got {sms_sent.count('9876500003')})")

        wa_ok[0] = False
        await db.users.update_one({"whatsapp_number": "9876500002"}, {"$set": {"sms_otp_sent_at": None}})
        r = await ask("9876500002")
        check(r.status_code == 200 and r.json()["message"] == "OTP sent by SMS", "WhatsApp down, SMS works: login still OK")

        sms_ok[0] = False
        await db.users.update_one({"whatsapp_number": "9876500002"}, {"$set": {"sms_otp_sent_at": None}})
        r = await ask("9876500002")
        check(r.status_code == 500, "both channels fail: 500 as before")

        wa_ok[0], sms_ok[0] = True, False
        await db.users.update_one({"whatsapp_number": "9876500002"}, {"$set": {"sms_otp_sent_at": None}})
        r = await ask("9876500002")
        check(r.status_code == 200 and r.json()["message"] == "OTP sent to WhatsApp", "SMS fails, WhatsApp works: OK")
        sms_ok[0] = True

        await db.feature_flags.update_one({"key": "sms_otp"}, {"$set": {"enabled": False, "allow_users": []}})
        u = await db.users.find_one({"whatsapp_number": "9876500001"})
        await db.feature_flags.update_one({"key": "sms_otp"}, {"$set": {"allow_users": [u["id"]]}})
        n = len(sms_sent)
        await ask("9876500004")
        check(len(sms_sent) == n, "flag off + allow list: other numbers get no SMS")
        await ask("9876500001")
        check(sms_sent[-1] == "9876500001", "flag off + allow list: the listed user gets SMS")

        old = settings.demo_whatsapp_number
        settings.demo_whatsapp_number = "9876500009"
        await db.feature_flags.update_one({"key": "sms_otp"}, {"$set": {"enabled": True}})
        nw, ns = len(wa_sent), len(sms_sent)
        r = await ask("9876500009")
        check(r.status_code == 200 and len(wa_sent) == nw and len(sms_sent) == ns, "demo number: no WhatsApp, no SMS")
        settings.demo_whatsapp_number = old


asyncio.run(unit())
asyncio.run(route())
print(f"{ok} checks passed")
