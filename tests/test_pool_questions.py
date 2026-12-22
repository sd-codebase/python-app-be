from app.routes.tests import pool_test_questions


def test_pool_rows_keep_order_and_section_marks():
    pool = {"sections": [
        {"marks_per_question": 4, "negative_marks": 1, "scoring": None, "question_ids": ["a", "b"]},
        {"marks_per_question": 3, "negative_marks": 0, "scoring": "partial", "question_ids": ["c"]},
    ]}
    found = {k: {"answer": "1", "type": "single", "has_integer_answer": False} for k in "abc"}
    rows = pool_test_questions(pool, found)
    assert [r["question_id"] for r in rows] == ["a", "b", "c"]
    assert [r["marks_per_question"] for r in rows] == [4, 4, 3]
    assert [r["negative_marks"] for r in rows] == [1, 1, 0]
    assert rows[2]["scoring"] == "partial"
