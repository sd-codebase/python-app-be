from datetime import datetime, timedelta

from app.admin.ai import performance as perf


def q(qid, status, secs, ans="A"):
    return {"question_id": qid, "status": status, "user_answer": ans if status else None, "time_spent_seconds": secs}


def attempt(day, ttype, qs, pct=None):
    return {"submitted_at": datetime(2026, 12, 1) + timedelta(days=day), "test_type": ttype, "negative_marks": 1, "questions": qs, "percentage": pct, "test_name": "T"}


META = {f"q{i}": {"subject_id": "s1", "chapter_id": "c1", "topic_id": "t1", "difficulty": 2} for i in range(1, 13)}
NAMES = {"topic": {"t1": "Newton laws"}, "chapter": {"c1": "Motion"}, "subject": {"s1": "Physics"}}


def test_web_extras_shapes_and_numbers():
    early = attempt(0, "chapter", [q("q1", "wrong", 10), q("q2", "wrong", 12), q("q3", "wrong", 40), q("q4", "correct", 150), q("q5", None, 5, None), q("q6", "wrong", 70)])
    late = attempt(8, "course", [q("q7", "correct", 20), q("q8", "correct", 25), q("q9", "correct", 30), q("q10", "correct", 90), q("q11", "correct", 45), q("q12", "wrong", 20)], pct=50)
    out = perf.web_extras([late, early], META, NAMES)  # order must not matter

    assert out["activity"]["tests"] == 2 and out["activity"]["active_days"] == 2
    assert out["activity"]["by_type"] == {"chapter": 1, "course": 1}
    assert out["mock_summary"]["count"] == 1 and out["mock_summary"]["best"] == 50
    assert [t["accuracy"] for t in out["test_trend"]][0] == 20.0  # earlier test first: 1 right of 5 answered
    assert out["guessing"]["quick_wrong"] == 2 and out["guessing"]["skipped_after_time"] == 1
    labels = {b["label"]: b for b in out["time_buckets"]}
    assert labels["Over 2 min"]["attempted"] == 1 and labels["Over 2 min"]["accuracy"] == 100.0
    assert out["subjects_detail"][0]["name"] == "Physics" and out["subjects_detail"][0]["skip_rate"] == round(100 / 12, 1)
    assert out["chapters"][0]["name"] == "Motion"
    # the concept got better between the first and the second half of the questions
    assert [c["name"] for c in out["improving_concepts"]] == ["Newton laws"] and out["declining_concepts"] == []


def test_web_extras_empty_is_safe():
    out = perf.web_extras([], {}, {"topic": {}, "chapter": {}, "subject": {}})
    assert out["activity"]["tests"] == 0 and out["mock_summary"] == {"count": 0} and out["chapters"] == []
