"""Connection pool and the set of collections the routes see."""
from contextlib import asynccontextmanager

import asyncpg

from app.pg.codec import loads
from app.pg.collection import Collection
from app.pg.query import Columns
from app.pg.schema import DOC_TABLES
from app.tenant import current_app_id

# Questions are shared between apps: one content row, one placement per app
QUESTION_COLUMNS = Columns({
    "id": ("id", "text"),
    "topic_id": ("topic_id", "text"),
    "chapter_id": ("chapter_id", "text"),
    "subject_id": ("subject_id", "text"),
    "course_id": ("course_id", "text"),
})


class Database:
    loads = staticmethod(loads)

    def __init__(self, pool: asyncpg.Pool, lock_pool: asyncpg.Pool):
        self.pool = pool
        # Separate, so that requests waiting on a lock can never use up the connections its holder needs
        self.lock_pool = lock_pool
        self._collections = {name: Collection(self, name, name) for name in DOC_TABLES}
        self._collections["questions"] = Collection(
            self, "questions", "app_questions", QUESTION_COLUMNS, read_only=True)

    def app_id(self) -> str:
        return current_app_id()

    @asynccontextmanager
    async def transaction(self):
        app_id = self.app_id()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # Row level security reads this; local to the transaction, so pooled connections stay clean
                await conn.execute("SELECT set_config('app.app_id', $1, true)", app_id)
                yield conn

    @asynccontextmanager
    async def lock(self, name: str):
        """One holder at a time per app and name, across all server processes."""
        async with self.lock_pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))", f"{self.app_id()}:{name}")
                yield

    async def close(self):
        await self.lock_pool.close()
        await self.pool.close()

    def __getattr__(self, name):
        try:
            return self.__dict__["_collections"][name]
        except KeyError:
            raise AttributeError(f"Unknown collection: {name}") from None

    def __getitem__(self, name):
        return getattr(self, name)


async def create_database(url: str) -> Database:
    return Database(await asyncpg.create_pool(url, min_size=1, max_size=20),
                    await asyncpg.create_pool(url, min_size=0, max_size=5))
