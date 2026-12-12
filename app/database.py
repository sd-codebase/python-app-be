from app.config import settings
from app.pg.database import Database, create_database

db: Database = None


async def connect_to_database():
    global db
    db = await create_database(settings.database_url)


async def close_database():
    if db:
        await db.pool.close()


def get_database():
    return db
