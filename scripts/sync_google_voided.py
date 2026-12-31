"""Ends Pro for Google Play purchases that were refunded or voided. Run from the app directory (uses its .env), e.g. hourly cron:

  cd /path/to/app && venv/bin/python scripts/sync_google_voided.py

Same work as POST /api/internal/subscriptions/sync-voided. Safe to run again (cursor in collection sub_meta).
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.utils.subscriptions import sync_google_voided  # noqa: E402


async def main():
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=8000)
    try:
        print(await sync_google_voided(client[settings.database_name]))
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
