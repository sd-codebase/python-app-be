"""Sign-in codes: limited guesses, and registering needs a recently entered code."""
import asyncio
import os

import httpx

from app.pg.database import create_database
from app.tenant import use_app

BASE = os.environ.get("API_URL", "http://127.0.0.1:8000")


def stored(phone):
    async def go():
        db = await create_database(os.environ["DATABASE_URL"])
        try:
            with use_app("neet"):
                return await db.users.find_one({"whatsapp_number": phone})
        finally:
            await db.pool.close()
    return asyncio.run(go())


def test_wrong_guesses_cancel_the_code_and_registration_needs_the_code():
    phone = "9000000001"
    with httpx.Client(base_url=BASE, headers={"X-App-Key": "neet"}, timeout=10) as c:
        post = lambda path, **body: c.post(f"/api/auth/{path}", json={"phone": phone, **body})
        assert post("send-whatsapp-otp").status_code == 200
        # the number alone registers nothing
        assert post("complete-registration", full_name="Someone Else").status_code == 400

        code = stored(phone)["otp_code"]
        wrong = "000000" if code != "000000" else "111111"
        for _ in range(4):
            assert post("verify-whatsapp-otp", otp=wrong).json()["detail"] == "Invalid OTP"
        assert "Too many" in post("verify-whatsapp-otp", otp=wrong).json()["detail"]
        assert post("verify-whatsapp-otp", otp=code).status_code == 400  # the real one is gone too

        assert post("send-whatsapp-otp").status_code == 200
        assert post("verify-whatsapp-otp", otp=stored(phone)["otp_code"]).json()["data"]["is_new_user"]
        assert post("complete-registration", full_name="The Owner").status_code == 200
