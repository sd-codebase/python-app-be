"""At most three unfinished items, even for requests sent at the same moment; lost generations end."""
import asyncio
import json
import os
import uuid
from datetime import datetime, timedelta

import asyncpg
import httpx

from app.pg.database import create_database
from app.tenant import use_app

BASE = os.environ.get("API_URL", "http://127.0.0.1:8000")


async def one_question():
    """A course with one question, so that generated tests complete and count."""
    admin = await asyncpg.connect(os.environ["ADMIN_DATABASE_URL"])
    try:
        uid = await admin.fetchval(
            "INSERT INTO questions (content_hash, content) VALUES ('limit', $1::jsonb) "
            "ON CONFLICT (content_hash) DO UPDATE SET content = excluded.content RETURNING uid",
            json.dumps({"question": "q", "answer": "a"}))
        await admin.execute(
            "INSERT INTO placements (app_id, id, question_uid, course_id, meta) "
            "VALUES ('mht-cet-pcb', 'limit-q', $1, 'r', $2::jsonb) ON CONFLICT DO NOTHING",
            uid, json.dumps({"id": "limit-q", "course_id": "r"}))
    finally:
        await admin.close()


def test_limit_holds_and_lost_generation_is_reported():
    phone, set_id = "9000000002", str(uuid.uuid4())

    async def go():
        db = await create_database(os.environ["DATABASE_URL"])
        with use_app("mht-cet-pcb"):
            await db.set_tests.insert_one({"id": set_id, "name": "S", "test_type": "course", "time_limit_minutes": 1,
                                           "subject_sections": [{"subject_id": "any", "sections": [{"question_count": 1}]}]})
            await one_question()
            await db.courses.delete_many({"id": "r"})
            await db.courses.insert_one({"id": "r", "name": "Course"})
            async with httpx.AsyncClient(base_url=BASE, headers={"X-App-Key": "mhtcetpcb"}, timeout=30) as c:
                await c.post("/api/auth/send-whatsapp-otp", json={"phone": phone})
                code = (await db.users.find_one({"whatsapp_number": phone}))["otp_code"]
                await c.post("/api/auth/verify-whatsapp-otp", json={"phone": phone, "otp": code})
                reg = await c.post("/api/auth/complete-registration", json={"phone": phone, "full_name": "Limit"})
                head = {"Authorization": f"Bearer {reg.json()['data']['access_token']}"}
                body = {"set_test_id": set_id, "reference_id": "r"}
                sent = await asyncio.gather(*[c.post("/api/user-tests/generate", json=body, headers=head) for _ in range(4)])
                codes = sorted(r.status_code for r in sent)
                assert codes.count(400) == 1, (codes, sent[0].text)

                test_id = str(uuid.uuid4())
                user = await db.users.find_one({"whatsapp_number": phone})
                await db.generated_tests.insert_one({
                    "id": test_id, "user_id": user["id"], "set_test_id": set_id, "set_test_name": "S",
                    "test_type": "course", "reference_id": "r", "reference_name": "", "generation_status": "pending",
                    "is_submitted": False, "created_at": datetime.utcnow() - timedelta(minutes=10)})
                got = (await c.get(f"/api/user-tests/{test_id}/status", headers=head)).json()["data"]
                assert got["generation_status"] == "failed", got
        await db.close()
    asyncio.run(go())
