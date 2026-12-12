"""Copy content from the per-app Mongo databases into PostgreSQL. Safe to rerun.

    python -m app.tools.import_content                 # all apps, then verify
    python -m app.tools.import_content neet jee-mains  # some apps
    python -m app.tools.import_content --verify-only
    python -m app.tools.import_content --only=offer_banner,predefined_tests
    python -m app.tools.import_content --users         # user data instead of content

With one database server per app, set SOURCE_MONGODB_URL_<APP_ID> (e.g. _MPSC_GS).

Mongo is only read. Each app is replaced in one transaction.
"""
import asyncio
import hashlib
import json
import math
import os
import sys
import time

import asyncpg
from pymongo import MongoClient

from app.pg.apps import APPS
from app.pg.codec import dumps, loads, prepare

CONTENT_COLLECTIONS = [
    "courses", "subjects", "chapters", "topics", "paragraphs", "set_tests", "predefined_tests",
    "exam_configs", "app_metadata", "global_notifications", "offer_banner", "pyq_papers",
    "pyq_questions", "pyq_paragraphs", "dpp_sets",
]
# What students and admins create; imported separately, when an app moves
USER_COLLECTIONS = [
    "users", "blacklisted_tokens", "generated_tests", "test_attempts", "predefined_test_attempts",
    "pyq_attempts", "dpp_attempts", "question_reports", "support_tickets", "support_limits",
    "activity_logs", "activity_devices",
]
# These fields make a question "the same question"; everything else belongs to the app's placement
SHARED_FIELDS = ("question", "options", "answer", "solutions", "difficulty")
PLACEMENT_COLUMNS = ("topic_id", "chapter_id", "subject_id", "course_id")


def clean(value, problems, where):
    """PostgreSQL JSON cannot hold NUL characters or NaN."""
    if isinstance(value, str):
        if "\x00" in value:
            problems.append(f"{where}: NUL character removed")
            return value.replace("\x00", "")
        return value
    if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
        problems.append(f"{where}: {value} replaced with null")
        return None
    if isinstance(value, dict):
        return {k: clean(v, problems, where) for k, v in value.items()}
    if isinstance(value, list):
        return [clean(v, problems, where) for v in value]
    return value


def mongo_docs(db, name, problems, app_id):
    for doc in db[name].find().batch_size(2000):
        if not isinstance(doc.get("_id"), str):
            doc.pop("_id", None)
        yield clean(doc, problems, f"{app_id}.{name} {doc.get('id')}")


async def import_users(pg, mongo, app_id, problems):
    db = mongo[app_id]
    async with pg.transaction():
        for name in USER_COLLECTIONS:
            await pg.execute(f"DELETE FROM {name} WHERE app_id = $1", app_id)
            batch, total = [], 0

            async def flush():
                if batch:
                    # a row breaking a unique rule is left out; verification then names it
                    await pg.executemany(f"INSERT INTO {name} (app_id, doc) VALUES ($1, $2::jsonb) "
                                         "ON CONFLICT DO NOTHING", batch)
                    batch.clear()

            for doc in mongo_docs(db, name, problems, app_id):
                batch.append((app_id, dumps(doc)))
                total += 1
                if len(batch) >= 2000:
                    await flush()
            await flush()
            stored = await pg.fetchval(f"SELECT count(*) FROM {name} WHERE app_id = $1", app_id)
            if stored != total:
                problems.append(f"{app_id}.{name}: {total - stored} duplicate rows left out")
    print(f"{app_id}: user data imported", flush=True)


def source_client(app_id):
    key = "SOURCE_MONGODB_URL_" + app_id.upper().replace("-", "_")
    return MongoClient(os.environ.get(key) or os.environ["SOURCE_MONGODB_URL"], serverSelectionTimeoutMS=8000)


def split_question(doc):
    content = {k: doc[k] for k in SHARED_FIELDS if k in doc}
    meta = {k: v for k, v in doc.items() if k not in SHARED_FIELDS}
    canonical = json.dumps(prepare(content), ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest(), canonical, meta


async def import_app(pg, mongo, app_id, problems, only=None):
    db = mongo[app_id]
    started = time.time()
    async with pg.transaction():
        for name in (only or CONTENT_COLLECTIONS):
            await pg.execute(f"DELETE FROM {name} WHERE app_id = $1", app_id)
            records = [(app_id, dumps(d)) for d in mongo_docs(db, name, problems, app_id)]
            if records:
                await pg.executemany(f"INSERT INTO {name} (app_id, doc) VALUES ($1, $2::jsonb)", records)

        if only:
            return
        await pg.execute("DELETE FROM placements WHERE app_id = $1", app_id)
        await pg.execute("CREATE TEMP TABLE staging (seq int, hash text, content text, id text, "
                         "topic_id text, chapter_id text, subject_id text, course_id text, meta text) "
                         "ON COMMIT DROP")
        batch, seq, seen = [], 0, set()

        async def flush():
            if batch:
                await pg.copy_records_to_table("staging", records=batch)
                batch.clear()

        for doc in mongo_docs(db, "questions", problems, app_id):
            if not doc.get("id") or doc["id"] in seen:
                problems.append(f"{app_id}.questions: missing or repeated id {doc.get('id')!r}, skipped")
                continue
            seen.add(doc["id"])
            digest, content, meta = split_question(doc)
            seq += 1
            columns = [meta.get(c) if isinstance(meta.get(c), str) else None for c in PLACEMENT_COLUMNS]
            batch.append((seq, digest, content, doc["id"], *columns, dumps(meta)))
            if len(batch) >= 5000:
                await flush()
        await flush()
        await pg.execute("ANALYZE staging")  # without statistics the join below picks a very slow plan
        await pg.execute("INSERT INTO questions (content_hash, content) "
                         "SELECT DISTINCT ON (hash) hash, content::jsonb FROM staging "
                         "ON CONFLICT (content_hash) DO NOTHING")
        await pg.execute(
            "INSERT INTO placements (app_id, id, question_uid, topic_id, chapter_id, subject_id, course_id, meta) "
            "SELECT $1, s.id, q.uid, s.topic_id, s.chapter_id, s.subject_id, s.course_id, s.meta::jsonb "
            "FROM staging s JOIN questions q ON q.content_hash = s.hash ORDER BY s.seq", app_id)
    print(f"{app_id}: {seq} questions in {time.time() - started:.0f}s", flush=True)


def no_negative_zero(value):
    """-0.0 and 0.0 are the same mark; PostgreSQL numbers keep only 0.0."""
    if isinstance(value, dict):
        return {k: no_negative_zero(v) for k, v in value.items()}
    if isinstance(value, list):
        return [no_negative_zero(v) for v in value]
    return 0.0 if isinstance(value, float) and value == 0 else value


def canonical(doc):
    return json.dumps(no_negative_zero(prepare(doc)), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


async def verify_app(pg, mongo, app_id, collections):
    """Every document must read back exactly as it is in Mongo, in the same order."""
    db, failures, total = mongo[app_id], [], 0
    for name in collections:
        table = "app_questions" if name == "questions" else name
        source = mongo_docs(db, name, [], app_id)
        count = 0
        async with pg.transaction():
            async for row in pg.cursor(f"SELECT doc::text AS doc FROM {table} WHERE app_id = $1 ORDER BY rowid",
                                       app_id, prefetch=2000):
                expected = next(source, None)
                if expected is None or canonical(loads(row["doc"])) != canonical(expected):
                    failures.append(f"{app_id}.{name} differs at row {count} id={expected and expected.get('id')}")
                    break
                count += 1
        missing = sum(1 for _ in source)
        if missing and not any(f.startswith(f"{app_id}.{name} ") for f in failures):
            failures.append(f"{app_id}.{name} is missing {missing} documents")
        total += count
    return total, failures


async def main(args):
    verify_only = "--verify-only" in args
    apps = [a for a in args if not a.startswith("--")] or list(APPS)
    users = "--users" in args
    only = next((a.split("=", 1)[1].split(",") for a in args if a.startswith("--only=")), None)
    if only and not set(only) <= set(CONTENT_COLLECTIONS):
        raise SystemExit("--only takes content collections other than questions")
    collections = only or (USER_COLLECTIONS if users else CONTENT_COLLECTIONS + ["questions"])
    pg = await asyncpg.connect(os.environ["ADMIN_DATABASE_URL"], command_timeout=3600)
    problems, failures = [], []
    try:
        if not verify_only:
            for app_id in apps:
                if users:
                    await import_users(pg, source_client(app_id), app_id, problems)
                else:
                    await import_app(pg, source_client(app_id), app_id, problems, only)
            await pg.execute("DELETE FROM questions q WHERE NOT EXISTS "
                             "(SELECT 1 FROM placements p WHERE p.question_uid = q.uid)")
            await pg.execute("ANALYZE")
        for app_id in apps:
            total, failed = await verify_app(pg, source_client(app_id), app_id, collections)
            failures += failed
            print(f"verify {app_id}: {total} documents identical, {len(failed)} failures", flush=True)
        row = await pg.fetchrow("SELECT (SELECT count(*) FROM placements) p, (SELECT count(*) FROM questions) q")
        print(f"placements={row['p']} shared question rows={row['q']}")
    finally:
        await pg.close()
    for line in (problems[:20] + failures[:20]):
        print(line)
    print(f"problems={len(problems)} failures={len(failures)}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv[1:])))
