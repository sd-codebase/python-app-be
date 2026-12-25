from motor.motor_asyncio import AsyncIOMotorClient
from app.config import settings
from app.utils.school import is_school

client: AsyncIOMotorClient = None
db = None


async def connect_to_mongo():
    global client, db
    client = AsyncIOMotorClient(settings.mongodb_url)
    db = client[settings.database_name]

    # Create indexes for unique constraints
    await db.courses.create_index("id", unique=True)
    await db.subjects.create_index("id", unique=True)
    await db.chapters.create_index("id", unique=True)
    await db.chapters.create_index([("order_num", 1), ("subject_id", 1)], unique=True)
    await db.topics.create_index("id", unique=True)
    await db.topics.create_index([("order_num", 1), ("chapter_id", 1)], unique=True)
    await db.questions.create_index("id", unique=True)
    await db.study_materials.create_index([("chapter_id", 1), ("order_num", 1)])
    # School apps repeat question text (same instruction, different table), and MHT-CET has genuinely different questions
    # that share text and answer (the options differ), so these databases have no unique text index
    if not is_school() and settings.database_name not in ("mht-cet-pcm", "mht-cet-pcb"):
        await db.questions.create_index([("question", 1), ("answer", 1)], unique=True)

    # User indexes
    await db.users.create_index("id", unique=True)
    await db.users.create_index("email", unique=True)

    # Support tickets: a user's latest ticket (24h limit) and the admin list
    await db.support_tickets.create_index([("user_id", 1), ("created_at", -1)])
    await db.support_tickets.create_index([("status", 1), ("created_at", -1)])
    await db.support_limits.create_index("user_id", unique=True)

    # Token blacklist index with TTL (auto-cleanup after token expiry)
    await db.blacklisted_tokens.create_index("token", unique=True)
    await db.blacklisted_tokens.create_index(
        "blacklisted_at",
        expireAfterSeconds=settings.access_token_expire_minutes * 60
    )

    # Generated tests indexes
    await db.generated_tests.create_index("id", unique=True)
    await db.generated_tests.create_index("user_id")
    # Per-user test lookups by type and date
    await db.generated_tests.create_index([
        ("user_id", 1),
        ("test_type", 1),
        ("created_at", -1)
    ])

    # Question lookups used by test generation (course/subject/chapter/topic pools of active questions)
    for field in ("course_id", "subject_id", "chapter_id", "topic_id"):
        await db.questions.create_index([(field, 1), ("is_active", 1)])

    # Pre-built tests (names are the defaults, same as the indexes already in production)
    try:
        await db.test_pool.create_index("id", unique=True)
        await db.test_pool.create_index([("test_type", 1), ("reference_id", 1), ("seq", 1)], unique=True)
        await db.test_pool.create_index([("test_type", 1), ("reference_id", 1), ("status", 1)])
    except Exception as e:  # the pool is optional: a server without it still generates tests on the spot
        print(f"test_pool indexes not created: {e}")

    # Predefined tests indexes
    await db.predefined_tests.create_index("id", unique=True)
    await db.predefined_tests.create_index("status")

    # Test attempts indexes (unified collection for all test types)
    await db.test_attempts.create_index("id", unique=True)
    await db.test_attempts.create_index("user_id")
    await db.test_attempts.create_index("test_id")
    await db.test_attempts.create_index("test_source")
    await db.test_attempts.create_index([("user_id", 1), ("submitted_at", -1)])

    # PYQ attempts (unlimited per paper per user; each attempt numbered)
    await db.pyq_attempts.create_index("id", unique=True)
    await db.pyq_attempts.create_index([("user_id", 1), ("paper_id", 1), ("attempt_no", 1)], unique=True)
    await db.pyq_attempts.create_index([("user_id", 1), ("started_at", -1)])

    # DPP attempts (numbered per user, date and subject set; attempt_no is missing on old rows = 1)
    await db.dpp_attempts.create_index("id", unique=True)
    try:  # the old index allowed only one attempt a day; re-attempts need attempt_no in the key
        await db.dpp_attempts.drop_index("user_id_1_date_1_subject_key_1")
    except Exception:
        pass
    await db.dpp_attempts.create_index([("user_id", 1), ("date", 1), ("subject_key", 1), ("attempt_no", 1)], unique=True)
    await db.dpp_attempts.create_index([("user_id", 1), ("status", 1), ("date", 1)])


    # Global notifications
    await db.global_notifications.create_index("id", unique=True)
    await db.global_notifications.create_index("api_version")

    # Activity logs (kept forever, no TTL); event_id is unique so retried batches don't duplicate
    await db.activity_logs.create_index("event_id", unique=True)
    await db.activity_logs.create_index([("device_id", 1), ("client_ts", -1)])
    await db.activity_logs.create_index([("user_id", 1), ("client_ts", -1)])
    await db.activity_logs.create_index([("session_id", 1), ("seq", 1)])
    await db.activity_logs.create_index([("client_ts", -1)])
    await db.activity_logs.create_index([("name", 1), ("client_ts", -1)])
    await db.activity_logs.create_index("props.phone", sparse=True)
    await db.activity_devices.create_index("device_id", unique=True)

    # Question reports
    await db.question_reports.create_index("id", unique=True)
    await db.question_reports.create_index([("question_id", 1), ("user_id", 1), ("status", 1)])
    await db.question_reports.create_index([("status", 1), ("created_at", -1)])


async def close_mongo_connection():
    global client
    if client:
        client.close()


def get_database():
    return db
