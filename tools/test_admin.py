"""Create a made-up admin account in every app of the LOCAL database, for browser tests."""
import asyncio
import os
import uuid
from datetime import datetime

from app.pg.apps import APPS
from app.pg.database import create_database
from app.tenant import use_app
from app.utils.security import hash_password

EMAIL, PASSWORD = "admin@example.com", "local-test-admin"


async def main():
    db = await create_database(os.environ["DATABASE_URL"])
    now = datetime.utcnow()
    for app_id in APPS:
        with use_app(app_id):
            await db.users.delete_many({"email": EMAIL})
            await db.users.insert_one({
                "id": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{app_id}.{EMAIL}")), "email": EMAIL,
                "full_name": f"Test Admin {app_id}", "password_hash": hash_password(PASSWORD), "role": "admin",
                "is_active": True, "is_verified": True, "created_at": now, "updated_at": now})
    await db.pool.close()
    print("test admin ready")


asyncio.run(main())
