"""The partners database (its own, separate from the app databases)."""
from motor.motor_asyncio import AsyncIOMotorClient

from app.partners.config import settings

_client = None


def client() -> AsyncIOMotorClient:
    global _client
    if _client is None:
        _client = AsyncIOMotorClient(settings.partners_mongodb_url, maxPoolSize=10, serverSelectionTimeoutMS=8000)
    return _client


def database():
    """Every route reads the database through this function (tests replace it)."""
    return client()[settings.partners_database_name]


async def ensure_indexes(db) -> None:
    await db.partners.create_index("id", unique=True)
    await db.partners.create_index("phone", unique=True)
    await db.partner_codes.create_index("code", unique=True)
    await db.partner_codes.create_index("partner_id")
    await db.partner_sales.create_index("payment_id", unique=True)
    await db.partner_sales.create_index([("partner_id", 1), ("created_at", -1)])
    await db.seat_batches.create_index("id", unique=True)
    await db.seats.create_index("id", unique=True)
    await db.seats.create_index([("partner_id", 1), ("status", 1)])
    await db.seats.create_index("batch_id")
    await db.otp.create_index("phone", unique=True)
    await db.partner_sessions.create_index("id", unique=True)
    await db.partner_audit.create_index("at")
