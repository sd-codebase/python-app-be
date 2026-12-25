from datetime import datetime

from app.utils.performance import compute, mock_progress


def q(qid, status, ans="a", sec=None):
    d = {"question_id": qid, "status": status, "user_answer": ans if status != "unanswered" else None}
    if sec is not None:
        d["time_spent_seconds"] = sec
    return d


def attempt(kind, qs, day=1, neg=1.0):
    return {"test_type": kind, "questions": qs, "negative_marks": neg, "score": 10, "max_score": 40, "percentage": 25.0, "submitted_at": datetime(2026, 12, day)}


def test_unlock_counts_only_timed_full_mocks():
    old = attempt("course", [q("1", "correct")])
    new = attempt("course", [q("1", "correct", sec=30)])
    chapter = attempt("chapter", [q("1", "correct", sec=30)])
    assert mock_progress([old, chapter, new, new]) == {"done": 2, "needed": 3, "unlocked": False}
    assert mock_progress([new, new, new])["unlocked"] is True


def test_numbers():
    meta = {str(i): {"subject_id": "s1", "chapter_id": "c1", "topic_id": "t1", "difficulty": 2} for i in range(1, 7)}
    qs = [q("1", "correct", sec=60), q("2", "correct", sec=200), q("3", "wrong", sec=5), q("4", "wrong", sec=50), q("5", "unanswered"), q("6", "correct", sec=40)]
    out = compute([attempt("course", qs)], meta, {"subject": {"s1": "Physics"}, "chapter": {"c1": "Optics"}, "topic": {"t1": "Lens formula"}})
    o = out["overall"]
    assert o["questions"] == 6 and o["attempted"] == 5
    assert o["accuracy"] == 60.0
    assert o["negative_marks_lost"] == 2.0
    assert out["time"]["quick_wrong"] == 1 and out["time"]["slow_correct"] == 1
    assert out["subjects"][0]["name"] == "Physics" and out["subjects"][0]["accuracy"] == 60.0
    assert out["weakest_concepts"][0]["name"] == "Lens formula"
    assert out["difficulty"] == [{"level": 2, "attempted": 5, "accuracy": 60.0}]
    assert len(out["mock_trend"]) == 1


def test_small_concepts_are_not_ranked():
    meta = {"1": {"subject_id": "s1", "chapter_id": "c1", "topic_id": "t1", "difficulty": 1}}
    out = compute([attempt("chapter", [q("1", "wrong", sec=10)])], meta, {"subject": {}, "chapter": {}, "topic": {}})
    assert out["weakest_concepts"] == [] and out["strongest_concepts"] == []


def test_plan_has_chapter_steps_and_weekly_mock():
    meta = {str(i): {"subject_id": "s1", "chapter_id": "c1", "topic_id": "t1", "difficulty": 1} for i in range(1, 7)}
    qs = [q(str(i), "wrong", sec=5) for i in range(1, 7)]
    out = compute([attempt("course", qs, neg=4.0)], meta, {"subject": {"s1": "Physics"}, "chapter": {"c1": "Optics"}, "topic": {"t1": "Lens formula"}})
    kinds = [s["kind"] for s in out["plan"]]
    assert kinds[0] == "concept" and "Lens formula" in out["plan"][0]["title"]
    assert "guess" in kinds and kinds[-1] == "mock"
