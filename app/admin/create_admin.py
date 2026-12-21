"""Create an admin or change their password: python -m app.admin.create_admin <whatsapp number>"""
import asyncio
import getpass
import sys
from datetime import datetime
from uuid import uuid4

from app.admin.db import panel
from app.utils.security import hash_password


async def main(phone: str, password: str) -> None:
    now = datetime.utcnow()
    await panel().admins.update_one(
        {"whatsapp_number": phone},
        {"$set": {"password_hash": hash_password(password), "is_active": True, "failed_attempts": 0, "updated_at": now},
         "$setOnInsert": {"id": str(uuid4()), "created_at": now}},
        upsert=True,
    )
    admin = await panel().admins.find_one({"whatsapp_number": phone})
    await panel().admin_sessions.update_many({"admin_id": admin["id"]}, {"$set": {"revoked": True}})
    print("Saved. Any open sessions of this admin were signed out.")


if __name__ == "__main__":
    if len(sys.argv) != 2 or len(sys.argv[1]) != 10 or not sys.argv[1].isdigit():
        sys.exit("Usage: python -m app.admin.create_admin <10-digit WhatsApp number>")
    password = getpass.getpass("New password (12 or more characters): ")
    if len(password) < 12 or password != getpass.getpass("Again: "):
        sys.exit("Too short, or the two did not match.")
    asyncio.run(main(sys.argv[1], password))
