"""Apply the schema and create the restricted role the API connects as.

    ADMIN_DATABASE_URL=... API_DB_PASSWORD=... python -m app.pg.migrate
"""
import asyncio
import os

import asyncpg

from app.pg.apps import APPS
from app.pg.schema import statements


async def migrate(admin_url: str, api_password: str) -> None:
    conn = await asyncpg.connect(admin_url)
    try:
        async with conn.transaction():
            await conn.execute("SELECT pg_advisory_xact_lock(727001)")
            await conn.execute(statements())
            for app_id, (name, _, _) in APPS.items():
                await conn.execute(
                    "INSERT INTO apps (app_id, name) VALUES ($1, $2) "
                    "ON CONFLICT (app_id) DO UPDATE SET name = EXCLUDED.name", app_id, name)
            # The API role is not the table owner, so row level security applies to it
            password = api_password.replace("'", "''")
            exists = await conn.fetchval("SELECT 1 FROM pg_roles WHERE rolname = 'api'")
            await conn.execute(f"{'ALTER' if exists else 'CREATE'} ROLE api LOGIN PASSWORD '{password}'")
            await conn.execute("GRANT USAGE ON SCHEMA public TO api")
            await conn.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO api")
            await conn.execute("GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO api")
            await conn.execute("REVOKE INSERT, UPDATE, DELETE ON apps, questions, placements FROM api")
    finally:
        await conn.close()


if __name__ == "__main__":
    asyncio.run(migrate(os.environ["ADMIN_DATABASE_URL"], os.environ["API_DB_PASSWORD"]))
