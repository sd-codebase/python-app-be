"""PostgreSQL schema. Run `python -m app.pg.migrate` with an owner connection to apply it."""

# table -> list of (index name, unique, expressions, where)
def _f(*fields):
    return ", ".join(f"(doc->'{f}')" for f in fields)


def _ix(*fields, unique=False, where=None):
    return (unique, _f(*fields), where)


DOC_TABLES = {
    "courses": [_ix("id", unique=True)],
    "subjects": [_ix("id", unique=True)],
    "chapters": [_ix("id", unique=True), _ix("subject_id", "order_num")],
    "topics": [_ix("id", unique=True), _ix("chapter_id", "order_num")],
    "paragraphs": [_ix("id", unique=True)],
    "set_tests": [_ix("id", unique=True)],
    "predefined_tests": [_ix("id", unique=True), _ix("status")],
    "exam_configs": [_ix("exam_type")],
    "app_metadata": [],
    "global_notifications": [_ix("id"), _ix("api_version")],
    "offer_banner": [_ix("_id", unique=True)],
    "ui_configs": [_ix("key", unique=True)],
    "ui_screens": [_ix("name", "version", unique=True)],
    "pyq_papers": [_ix("id", unique=True), _ix("slug", unique=True)],
    "pyq_questions": [_ix("id", unique=True), _ix("paper_id", "q_no", unique=True)],
    "pyq_paragraphs": [_ix("id"), _ix("paper_id")],
    "dpp_sets": [_ix("key", "subject_key", unique=True)],
    "users": [
        _ix("id", unique=True),
        _ix("email", unique=True),
        _ix("whatsapp_number", unique=True, where="jsonb_typeof(doc->'whatsapp_number') = 'string'"),
    ],
    "blacklisted_tokens": [_ix("token", unique=True)],
    "generated_tests": [_ix("id", unique=True), _ix("user_id", "test_type", "created_at")],
    "test_attempts": [_ix("id", unique=True), _ix("user_id", "submitted_at"), _ix("test_id"),
                      _ix("submit_once", unique=True)],
    "predefined_test_attempts": [_ix("id", unique=True), _ix("user_id"), _ix("test_id")],
    "pyq_attempts": [_ix("id", unique=True), _ix("user_id", "paper_id", "attempt_no", unique=True)],
    "dpp_attempts": [_ix("id", unique=True), _ix("user_id", "date", "subject_key", unique=True)],
    "question_reports": [_ix("id", unique=True), _ix("question_id", "user_id", "status")],
    "support_tickets": [_ix("id"), _ix("user_id", "created_at"), _ix("status", "created_at")],
    "support_limits": [_ix("user_id", unique=True)],
    "activity_logs": [_ix("event_id", unique=True), _ix("device_id", "client_ts"),
                      _ix("user_id", "client_ts"), _ix("client_ts")],
    "activity_devices": [_ix("device_id", unique=True)],
}

# The small fields test generation reads for every question of a course. A copy sits on each
# placement (kept up to date by triggers), so choosing questions never opens the large content.
PICK_FIELDS = ("id", "answer", "has_integer_answer", "type", "level", "subject_id", "chapter_id",
               "topic_id", "course_id", "paragraph_id", "is_active")

_PICK = """
ALTER TABLE placements ADD COLUMN IF NOT EXISTS pick jsonb;
CREATE OR REPLACE FUNCTION placement_pick() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    SELECT COALESCE(jsonb_object_agg(key, value), '{{}}'::jsonb) INTO NEW.pick
    FROM jsonb_each((SELECT content FROM questions WHERE uid = NEW.question_uid) || NEW.meta)
    WHERE key = ANY (ARRAY[{fields}]);
    RETURN NEW;
END $$;
CREATE OR REPLACE TRIGGER placement_pick BEFORE INSERT OR UPDATE OF meta, question_uid ON placements
    FOR EACH ROW EXECUTE FUNCTION placement_pick();
CREATE OR REPLACE FUNCTION question_repick() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE placements SET meta = meta WHERE question_uid = NEW.uid;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER question_repick AFTER UPDATE OF content ON questions
    FOR EACH ROW EXECUTE FUNCTION question_repick();
UPDATE placements SET meta = meta WHERE pick IS NULL;
""".format(fields=", ".join(f"'{f}'" for f in PICK_FIELDS))

_RLS = """
ALTER TABLE {table} ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS tenant ON {table};
CREATE POLICY tenant ON {table}
    USING (app_id = current_setting('app.app_id', true))
    WITH CHECK (app_id = current_setting('app.app_id', true));
"""


def statements() -> str:
    sql = ["""
CREATE TABLE IF NOT EXISTS apps (
    app_id text PRIMARY KEY,
    name text NOT NULL,
    settings jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS questions (
    uid bigserial PRIMARY KEY,
    content_hash text NOT NULL UNIQUE,
    content jsonb NOT NULL
);
CREATE TABLE IF NOT EXISTS placements (
    app_id text NOT NULL REFERENCES apps,
    id text NOT NULL,
    question_uid bigint NOT NULL REFERENCES questions,
    rowid bigserial,
    topic_id text,
    chapter_id text,
    subject_id text,
    course_id text,
    meta jsonb NOT NULL,
    PRIMARY KEY (app_id, id)
);
CREATE INDEX IF NOT EXISTS placements_topic ON placements (app_id, topic_id);
CREATE INDEX IF NOT EXISTS placements_chapter ON placements (app_id, chapter_id);
CREATE INDEX IF NOT EXISTS placements_subject ON placements (app_id, subject_id);
CREATE INDEX IF NOT EXISTS placements_course ON placements (app_id, course_id);
CREATE INDEX IF NOT EXISTS placements_question ON placements (question_uid);
CREATE OR REPLACE VIEW app_questions WITH (security_invoker = true) AS
    SELECT p.app_id, p.rowid, p.id, p.topic_id, p.chapter_id, p.subject_id, p.course_id,
           q.content || p.meta AS doc
    FROM placements p JOIN questions q ON q.uid = p.question_uid;
""", _PICK, _RLS.format(table="placements")]
    for table, indexes in DOC_TABLES.items():
        sql.append(f"""
CREATE TABLE IF NOT EXISTS {table} (
    app_id text NOT NULL REFERENCES apps,
    rowid bigserial PRIMARY KEY,
    doc jsonb NOT NULL
);
CREATE INDEX IF NOT EXISTS {table}_app ON {table} (app_id, rowid);
""")
        for n, (unique, exprs, cond) in enumerate(indexes):
            sql.append(f"CREATE {'UNIQUE ' if unique else ''}INDEX IF NOT EXISTS {table}_ix{n} "
                       f"ON {table} (app_id, {exprs}){f' WHERE {cond}' if cond else ''};")
        sql.append(_RLS.format(table=table))
    return "\n".join(sql)
