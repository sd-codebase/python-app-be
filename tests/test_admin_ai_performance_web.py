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


def test_full_dashboard_counts_only_real_mocks_and_computes_waterfall():
    from datetime import datetime
    from app.admin.ai.performance import full_dashboard
    def mock(day, n_right, n_wrong, n_skip):
        qs = [{"question_id": f"q{i}", "user_answer": "a", "status": "correct", "time_spent_seconds": 40} for i in range(n_right)]
        qs += [{"question_id": f"w{i}", "user_answer": "b", "status": "wrong", "time_spent_seconds": 50} for i in range(n_wrong)]
        qs += [{"question_id": f"s{i}", "user_answer": None, "status": "unanswered", "time_spent_seconds": 60} for i in range(n_skip)]
        return {"test_type": "course", "submitted_at": datetime(2026, 12, day), "questions": qs, "marks_per_question": 4, "negative_marks": 1,
                "score": n_right * 4 - n_wrong, "max_score": 40, "percentage": 10, "time_limit_minutes": 60, "time_taken_seconds": 1800, "test_name": f"M{day}"}
    junk = mock(1, 0, 0, 10)  # everything skipped: not a real sitting
    f = full_dashboard([junk, mock(5, 5, 3, 2)], {}, {"subject": {}, "chapter": {}, "topic": {}}, 10)
    assert len(f["mocks"]) == 1
    assert f["latest_mock_waterfall"] == {"maximum": 40, "skipped_not_earned": 8.0, "wrong_not_earned": 12.0, "negative_marks": 3.0, "score": 17}
    assert f["funnel"]["questions"] == 20 and f["coverage"]["chapters_total"] == 10


def test_missing_rank_is_filled_from_static_data_without_writing(monkeypatch):
    import asyncio, os
    os.environ.setdefault("ADMIN_MONGODB_URL", "mongodb://x"); os.environ.setdefault("ADMIN_JWT_SECRET", "t" * 40)
    from app.admin import ai_insights
    import app.utils.rank_prediction as rp

    async def fake(db, score, max_score, test_type, reference_id):
        return {"percentile": 50, "predicted_rank": 1000, "rank_range": {"lower": 900, "upper": 1100}}

    monkeypatch.setattr(rp, "get_rank_prediction_from_test", fake)
    have = {"test_type": "course", "reference_id": "r", "max_score": 720, "score": 100}
    keep = {"test_type": "course", "reference_id": "r", "max_score": 720, "score": 100, "rank_prediction": {"predicted_rank": 7}}
    chapter = {"test_type": "chapter", "reference_id": "r", "max_score": 40, "score": 10}
    asyncio.run(ai_insights._fill_missing_ranks(None, [have, keep, chapter]))
    assert have["rank_prediction"]["predicted_rank"] == 1000
    assert keep["rank_prediction"]["predicted_rank"] == 7
    assert "rank_prediction" not in chapter
