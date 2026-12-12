"""A submission sent twice is recorded once; a retake with other answers is a new attempt."""
import asyncio
import os
import uuid

import httpx

from app.pg.database import create_database
from app.tenant import use_app

BASE = os.environ.get("API_URL", "http://127.0.0.1:8000")


def add_published_test(test_id):
    async def go():
        db = await create_database(os.environ["DATABASE_URL"])
        try:
            with use_app("jee-advanced"):
                await db.predefined_tests.insert_one({
                    "id": test_id, "status": "published", "name": "T", "test_type": "course", "reference_id": "r",
                    "total_questions": 1, "questions": [{"question_id": "q1", "answer": "a"}]})
        finally:
            await db.pool.close()
    asyncio.run(go())


def test_double_submit_is_one_attempt():
    test_id, phone = str(uuid.uuid4()), "9999999999"
    add_published_test(test_id)

    async def go():
        async with httpx.AsyncClient(base_url=BASE, headers={"X-App-Key": "jeeadvanced"}, timeout=20) as c:
            await c.post("/api/auth/send-whatsapp-otp", json={"phone": phone})
            data = (await c.post("/api/auth/verify-whatsapp-otp", json={"phone": phone, "otp": "123456"})).json()["data"]
            if data.get("is_new_user"):
                data = (await c.post("/api/auth/complete-registration",
                                     json={"phone": phone, "full_name": "Twice"})).json()["data"]
            head = {"Authorization": f"Bearer {data['access_token']}"}
            body = {"test_id": test_id, "test_source": "predefined", "time_taken_seconds": 5,
                    "answers": [{"question_id": "q1", "user_answer": "a"}]}
            send = lambda b: c.post("/api/tests/submit", json=b, headers=head)
            together = await asyncio.gather(*[send(body) for _ in range(5)])
            assert [r.status_code for r in together] == [200] * 5, together[0].text
            assert len({r.json()["data"]["attempt_id"] for r in together}) == 1
            assert (await send(body)).json()["data"]["attempt_id"] == together[0].json()["data"]["attempt_id"]
            retake = await send({**body, "answers": [{"question_id": "q1", "user_answer": "b"}]})
            assert retake.json()["data"]["attempt_id"] != together[0].json()["data"]["attempt_id"]
    asyncio.run(go())
