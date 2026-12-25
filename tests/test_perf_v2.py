from datetime import datetime, timedelta

from app.utils import perf_v2 as v

NOW = datetime(2026, 12, 20, 10, 0, 0)


def q(qid, status, t=40, ans="a"):
    d = {"question_id": qid, "status": status, "user_answer": None if status is None else ans}
    if t is not None:
        d["time_spent_seconds"] = t
    return d


def mock(test_id, minutes, answered, total=10, timed=True, when=NOW):
    qs = [q(f"q{i}", "correct" if i < answered else None, 40 if timed else None) for i in range(total)]
    return {"test_type": "course", "test_id": test_id, "time_taken_seconds": minutes * 60, "questions": qs, "submitted_at": when}


def test_mock_check_reasons():
    assert v.mock_check(mock("a", 60, 8)) == (True, "Counted")
    assert v.mock_check(mock("a", 20, 8))[1] == "Under 30 minutes"
    assert v.mock_check(mock("a", 60, 3))[1] == "Under 40% answered"
    assert v.mock_check(mock("a", 60, 8, timed=False))[1] == "Taken with an older app version"


def test_counted_progress_counts_same_mock_once():
    attempts = [mock("a", 60, 8, when=NOW), mock("a", 60, 8, when=NOW - timedelta(days=1)), mock("b", 60, 8, when=NOW - timedelta(days=2)),
                {"test_type": "chapter", "questions": []}]
    p = v.counted_progress(attempts, 3)
    assert p["done"] == 2 and not p["unlocked"]
    assert [m["reason"] for m in p["mocks"]] == ["Counted", "Same mock taken again", "Counted"]


def test_labels_and_mastery():
    assert v.label_for(2, 10) == (None, False)
    assert v.label_for(4, 30) == ("Weak", True)
    assert v.label_for(6, 55) == ("Average", False)
    assert v.label_for(6, 80) == ("Strong", False)
    assert [v.mastery_for(a) for a in (20, 50, 70, 90)] == ["Starting", "Getting there", "Solid", "Mastered"]


def test_tiers_split_in_thirds():
    t = v.tiers_from_counts({"a": 30, "b": 20, "c": 10, "d": 0})
    assert t == {"a": "often", "b": "sometimes", "c": "rarely"}


def test_chapter_rows_priority_and_next_fix():
    meta = {f"x{i}": {"chapter_id": "X", "subject_id": "P"} for i in range(6)}
    meta.update({f"y{i}": {"chapter_id": "Y", "subject_id": "P"} for i in range(6)})
    meta.update({f"z{i}": {"chapter_id": "Z", "subject_id": "P"} for i in range(3)})
    names = {"chapter": {"X": "Optics", "Y": "Heat", "Z": "Waves"}, "subject": {"P": "Physics"}, "topic": {}}
    qs = [q(f"x{i}", "wrong" if i < 4 else "correct") for i in range(6)] + [q(f"y{i}", "correct") for i in range(6)] + [q(f"z{i}", "wrong") for i in range(3)]
    att = [{"questions": qs, "marks_per_question": 4, "negative_marks": 1, "submitted_at": NOW}]
    rows = v.chapter_rows(att, meta, names, {"X": "often"})
    by = {r["name"]: r for r in rows}
    assert by["Optics"]["label"] == "Weak" and by["Optics"]["marks_lost"] == 20
    assert by["Heat"]["label"] == "Strong" and by["Heat"]["priority"] == 0
    assert by["Waves"]["early_read"] is True
    # Waves loses marks too but is only an early read, so Optics is the next fix
    assert v.next_fix(rows)["name"] == "Optics"


def test_wins_compare_halves():
    meta = {f"x{i}": {"chapter_id": "X"} for i in range(8)}
    names = {"chapter": {"X": "Optics"}, "subject": {}, "topic": {}}
    early = {"questions": [q(f"x{i}", "wrong") for i in range(4)], "submitted_at": NOW - timedelta(days=5)}
    late = {"questions": [q(f"x{i}", "correct") for i in range(4, 8)], "submitted_at": NOW}
    w = v.wins([late, early], meta, names)
    assert w == [{"chapter_id": "X", "name": "Optics", "before": 0, "after": 100, "gain": 100}]


def test_suggest_reason_rules_in_order():
    assert v.suggest_reason({"user_answer": None}, 60, 50, 3600)[0] == "blank"
    assert v.suggest_reason(q("a", "wrong", 10), 60, 80, 3600, answered_at=3500)[0] == "time"
    assert v.suggest_reason(q("a", "wrong", 10), 60, 80, 3600)[0] == "silly"
    assert v.suggest_reason(q("a", "wrong", 10), 60, 30, 3600)[0] == "guess"
    assert v.suggest_reason(q("a", "wrong", 150), 60, 80, 3600)[0] == "concept"
    assert v.suggest_reason(q("a", "wrong", 60), 60, 30, 3600)[0] == "concept"
    assert v.suggest_reason(q("a", "wrong", 60), 60, 55, 3600)[0] == "unknown"
    assert v.suggest_reason(q("a", "wrong", None), None, None, None)[0] == "unknown"


def test_after_retry_schedule():
    d = {"tries": 0, "right_streak": 0}
    r1 = v.after_retry(d, True, NOW)
    assert r1["status"] == "open" and r1["next_retry_at"] == NOW + timedelta(days=7)
    r2 = v.after_retry({**d, **r1}, True, NOW)
    assert r2["status"] == "resolved" and r2["next_retry_at"] is None
    r3 = v.after_retry({**d, **r1}, False, NOW)
    assert r3["right_streak"] == 0 and r3["next_retry_at"] == NOW + timedelta(days=3)
