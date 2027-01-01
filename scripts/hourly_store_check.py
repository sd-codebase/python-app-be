"""Hourly backup for store refunds (cron): Google's voided-purchases list + a status check of the last 3 days' Play orders.
Catches any refund whose real-time notice was missed. Runs whether or not payments are switched on; logs to payment_events.
Run from the app directory (uses its .env):

  cd /var/www/apps/<app>-backend && venv/bin/python scripts/hourly_store_check.py
"""
import asyncio
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from motor.motor_asyncio import AsyncIOMotorClient  # noqa: E402

from app.config import settings  # noqa: E402
from app.utils.subscriptions import hourly_store_check  # noqa: E402


async def main():
    client = AsyncIOMotorClient(settings.mongodb_url, serverSelectionTimeoutMS=8000)
    try:
        print(await hourly_store_check(client[settings.database_name]))
    finally:
        client.close()


if __name__ == "__main__":
    asyncio.run(main())
