"""A Mongo-like collection over one PostgreSQL table, always scoped to the current app."""
from types import SimpleNamespace

import asyncpg
from pymongo import ReturnDocument
from pymongo.errors import BulkWriteError, DuplicateKeyError

from app.pg.aggregate import AggregateCursor
from app.pg.codec import dumps
from app.pg.query import (Columns, Params, apply_update, equality_fields, order_by, project, select_expression,
                          uses_only, where)
from app.pg.schema import PICK_FIELDS


class Collection:
    def __init__(self, database, name: str, table: str, columns: Columns = None, read_only: bool = False):
        self.database = database
        self.name = name
        self.table = table
        self.columns = columns or Columns()
        self.read_only = read_only

    # ---- reads ----

    def _select(self, filter_, sort=None, skip=0, limit=0, for_update=False, projection=None):
        params = Params()
        # app_id is filtered here as well as by row level security
        app = params.add(self.database.app_id())
        matching = f"WHERE app_id = {app} AND {where(filter_, params, self.columns)} {order_by(sort, self.columns)}"
        source = self.table
        columns = select_expression(projection)
        if source == "app_questions" and uses_only(projection, filter_, sort, PICK_FIELDS):
            # everything asked for is in the small copy on the placement; skip the shared content
            source = "(SELECT app_id, rowid, id, topic_id, chapter_id, subject_id, course_id, pick AS doc " \
                     "FROM placements) picked"
            columns = "doc::text"  # already small; trimming per row in SQL cost more than the read
        sql = f"SELECT rowid, {columns} AS doc FROM {source} {matching}"
        if limit:
            sql += f" LIMIT {int(limit)}"
        if skip:
            sql += f" OFFSET {int(skip)}"
        if for_update:
            sql += " FOR UPDATE"
        return sql, params.values

    async def _rows(self, filter_, sort=None, skip=0, limit=0, projection=None):
        sql, values = self._select(filter_, sort, skip, limit, projection=projection)
        async with self.database.transaction() as conn:
            return await conn.fetch(sql, *values)

    def find(self, filter=None, projection=None, sort=None):
        return Cursor(self, filter or {}, projection, list(sort) if sort else [])

    async def find_one(self, filter=None, projection=None, sort=None):
        docs = await self.find(filter, projection, sort).limit(1).to_list(length=1)
        return docs[0] if docs else None

    async def count_documents(self, filter):
        params = Params()
        app = params.add(self.database.app_id())
        sql = f"SELECT count(*) FROM {self.table} WHERE app_id = {app} AND {where(filter, params, self.columns)}"
        async with self.database.transaction() as conn:
            return await conn.fetchval(sql, *params.values)

    async def distinct(self, field, filter=None):
        seen = []
        for doc in await self.find(filter, {field: 1, "_id": 0}).to_list(length=None):
            if field in doc and doc[field] not in seen:
                seen.append(doc[field])
        return seen

    def aggregate(self, pipeline, **_):
        return AggregateCursor(self, pipeline)

    # ---- writes ----

    def _writable(self):
        if self.read_only:
            raise RuntimeError(f"{self.name} is read-only in the API; load content with the importer")

    async def _insert(self, conn, doc):
        await conn.execute(f"INSERT INTO {self.table} (app_id, doc) VALUES ($1, $2::jsonb)",
                           self.database.app_id(), dumps(doc))

    async def insert_one(self, document):
        self._writable()
        try:
            async with self.database.transaction() as conn:
                await self._insert(conn, document)
        except asyncpg.UniqueViolationError as e:
            raise DuplicateKeyError(str(e), 11000) from e
        return SimpleNamespace(inserted_id=document.get("id"))

    async def insert_many(self, documents, ordered=True):
        self._writable()
        errors, inserted = [], 0
        async with self.database.transaction() as conn:
            for index, doc in enumerate(documents):
                try:
                    async with conn.transaction():  # savepoint, so one duplicate does not lose the rest
                        await self._insert(conn, doc)
                    inserted += 1
                except asyncpg.UniqueViolationError as e:
                    errors.append({"index": index, "code": 11000, "errmsg": str(e)})
                    if ordered:
                        break
        if errors:
            raise BulkWriteError({"writeErrors": errors, "nInserted": inserted})
        return SimpleNamespace(inserted_ids=[d.get("id") for d in documents])

    async def _update(self, filter_, update, upsert, many, sort=None):
        """Returns (matched, modified, before, after, upserted)."""
        self._writable()
        matched = modified = 0
        before = after = None
        try:
            async with self.database.transaction() as conn:
                sql, values = self._select(filter_, sort, limit=0 if many else 1, for_update=True)
                rows = await conn.fetch(sql, *values)
                for row in rows:
                    old = self.database.loads(row["doc"])
                    new = apply_update(old, update, inserting=False)
                    matched += 1
                    if before is None:
                        before, after = old, new
                    if dumps(new) != dumps(old):
                        modified += 1
                        await conn.execute(f"UPDATE {self.table} SET doc = $1::jsonb WHERE rowid = $2",
                                           dumps(new), row["rowid"])
                if not rows and upsert:
                    after = apply_update(equality_fields(filter_), update, inserting=True)
                    await self._insert(conn, after)
                    return 0, 0, None, after, True
        except asyncpg.UniqueViolationError as e:
            raise DuplicateKeyError(str(e), 11000) from e
        return matched, modified, before, after, False

    async def update_one(self, filter, update, upsert=False):
        matched, modified, _, after, upserted = await self._update(filter, update, upsert, many=False)
        return SimpleNamespace(matched_count=matched, modified_count=modified,
                               upserted_id=(after or {}).get("id") if upserted else None)

    async def update_many(self, filter, update):
        matched, modified, _, _, _ = await self._update(filter, update, False, many=True)
        return SimpleNamespace(matched_count=matched, modified_count=modified, upserted_id=None)

    async def find_one_and_update(self, filter, update, projection=None, sort=None, upsert=False,
                                  return_document=ReturnDocument.BEFORE):
        _, _, before, after, _ = await self._update(filter, update, upsert, many=False, sort=sort)
        doc = after if return_document == ReturnDocument.AFTER else before
        return project(doc, projection) if doc is not None else None

    async def _delete(self, filter_, many):
        self._writable()
        params = Params()
        app = params.add(self.database.app_id())
        cond = f"app_id = {app} AND {where(filter_, params, self.columns)}"
        if not many:
            cond = f"rowid = (SELECT rowid FROM {self.table} WHERE {cond} ORDER BY rowid LIMIT 1)"
        async with self.database.transaction() as conn:
            status = await conn.execute(f"DELETE FROM {self.table} WHERE {cond}", *params.values)
        return SimpleNamespace(deleted_count=int(status.split()[-1]))

    async def delete_one(self, filter):
        return await self._delete(filter, many=False)

    async def delete_many(self, filter):
        return await self._delete(filter, many=True)


class Cursor:
    def __init__(self, collection, filter_, projection, sort):
        self.collection, self.filter, self.projection = collection, filter_, projection
        self._sort, self._skip, self._limit = sort, 0, 0

    def sort(self, key_or_list, direction=1):
        self._sort = [(key_or_list, direction)] if isinstance(key_or_list, str) else list(key_or_list)
        return self

    def skip(self, n):
        self._skip = n
        return self

    def limit(self, n):
        self._limit = n
        return self

    async def to_list(self, length=None):
        limit = self._limit
        if length:
            limit = min(limit, length) if limit else length
        rows = await self.collection._rows(self.filter, self._sort, self._skip, limit, self.projection)
        loads = self.collection.database.loads
        return [project(loads(row["doc"]), self.projection) for row in rows]

    async def __aiter__(self):
        for doc in await self.to_list():
            yield doc
