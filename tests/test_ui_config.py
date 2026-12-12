"""Screen settings: per app, versioned, and only known blocks and actions."""
import asyncio
import os

import httpx

from app.pg.apps import resolve_key
from app.pg.database import create_database
from app.tenant import use_app

BASE = os.environ.get("API_URL", "http://127.0.0.1:8000")


def client(app_key):
    return httpx.Client(base_url=BASE, headers={"X-App-Key": app_key}, timeout=10)


def admin(c):
    c.post("/api/auth/send-whatsapp-otp", json={"phone": os.environ.get("DEMO_PHONE", "9999999999")})
    r = c.post("/api/auth/verify-whatsapp-otp",
               json={"phone": os.environ.get("DEMO_PHONE", "9999999999"), "otp": os.environ.get("DEMO_OTP", "123456")})
    data = r.json()["data"]
    if data.get("is_new_user"):
        r = c.post("/api/auth/complete-registration",
                   json={"phone": os.environ.get("DEMO_PHONE", "9999999999"), "full_name": "Test Admin"})
        data = r.json()["data"]
    make_admin(c.headers["X-App-Key"])
    return {"Authorization": f"Bearer {data['access_token']}"}


def make_admin(app_key):
    async def go():
        db = await create_database(os.environ["DATABASE_URL"])
        try:
            with use_app(resolve_key(app_key)):
                await db.users.update_many({}, {"$set": {"role": "admin"}})
        finally:
            await db.pool.close()
    asyncio.run(go())


HOME = {"blocks": [{"type": "banner", "text": "New papers added", "tone": "info"}]}


def test_save_is_per_app_and_versioned():
    with client("mpscgs") as mpsc, client("policebharti") as police:
        head = admin(mpsc)
        before = mpsc.get("/api/public/ui-config").json()["data"]["version"]
        saved = mpsc.put("/api/admin/ui-config", json={"home": HOME}, headers=head)
        assert saved.status_code == 200, saved.text
        assert saved.json()["data"]["version"] == before + 1
        assert mpsc.get("/api/public/ui-config").json()["data"]["home"] == HOME
        assert police.get("/api/public/ui-config").json()["data"].get("home") != HOME
        cleared = mpsc.put("/api/admin/ui-config", json={"home": None}, headers=head)
        assert "home" not in cleared.json()["data"]


def test_unknown_blocks_and_actions_are_refused():
    with client("mpscgs") as c:
        head = admin(c)
        for bad in ({"blocks": [{"type": "script", "text": "x"}]},
                    {"blocks": [{"type": "banner", "text": "x", "action": {"type": "eval"}}]},
                    {"blocks": [{"type": "banner", "text": "x", "action": {"type": "url", "url": "javascript:alert(1)"}}]},
                    {"blocks": []}):
            assert c.put("/api/admin/ui-config", json={"home": bad}, headers=head).status_code == 422, bad


def test_saving_needs_an_admin():
    with client("mpscgs") as c:
        assert c.put("/api/admin/ui-config", json={}).status_code in (401, 403)


def test_ad_settings_accept_only_real_unit_ids():
    with client("mpscgs") as c:
        head = admin(c)
        bad = {"app": {"ads": {"android": {"banner": "not-an-ad-unit"}}}}
        assert c.put("/api/admin/ui-config", json=bad, headers=head).status_code == 422
        good = {"app": {"ads": {"banner_enabled": False, "ios": {"rewarded": "ca-app-pub-1234567890123456/1234567890"}}}}
        assert c.put("/api/admin/ui-config", json=good, headers=head).status_code == 200
        ads = c.get("/api/public/ui-config").json()["data"]["app"]["ads"]
        assert ads["banner_enabled"] is False and ads["ios"]["rewarded"].endswith("/1234567890")
        c.put("/api/admin/ui-config", json={}, headers=head)
