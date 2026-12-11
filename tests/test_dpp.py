from datetime import date

from app.routes import dpp
from app.routes.dpp import compute_streak, marking, score_dpp_question


def d(s):
    return date.fromisoformat(s)


def test_streak_counts_consecutive_days_ending_today():
    days = {d("2026-12-08"), d("2026-12-09"), d("2026-12-10"), d("2026-12-11")}
    out = compute_streak(days, d("2026-12-11"))
    assert out["current"] == 4 and out["best"] == 4 and out["submitted_today"] is True


def test_streak_stays_alive_until_midnight_when_today_not_done():
    days = {d("2026-12-09"), d("2026-12-10")}
    out = compute_streak(days, d("2026-12-11"))
    assert out["current"] == 2 and out["submitted_today"] is False


def test_streak_breaks_after_a_missed_day():
    days = {d("2026-12-05"), d("2026-12-06"), d("2026-12-07"), d("2026-12-10")}
    out = compute_streak(days, d("2026-12-11"))
    assert out["current"] == 1 and out["best"] == 3


def test_streak_week_states():
    days = {d("2026-12-07"), d("2026-12-09")}  # Mon, Wed
    week = compute_streak(days, d("2026-12-11"))["week"]  # Friday
    assert [w["state"] for w in week] == ["done", "missed", "done", "missed", "today", "upcoming", "upcoming"]


def test_no_submissions():
    out = compute_streak(set(), d("2026-12-11"))
    assert out["current"] == 0 and out["best"] == 0


def test_marking_per_course(monkeypatch):
    monkeypatch.setattr(dpp, "_course", lambda: "neet")
    assert marking({"type": None}) == {"marks": 4.0, "negative": 1.0, "scoring": None}
    monkeypatch.setattr(dpp, "_course", lambda: "jee-advanced")
    assert marking({"type": "Multiple Correct"})["scoring"] == "jee_adv_multi"
    assert marking({"type": "Single Correct"})["marks"] == 3.0
    monkeypatch.setattr(dpp, "_course", lambda: "mpsc-gs")
    assert marking({"type": None}) == {"marks": 2.0, "negative": 0.5, "scoring": None}
    monkeypatch.setattr(dpp, "_course", lambda: "jee-mains")
    assert marking({"has_integer_answer": True})["negative"] == 0.0


def test_score_numeric_without_type_compares_by_value():
    q = {"correct_answer": "1.2", "type": None, "has_integer_answer": True, "marks": 4, "negative": 0, "scoring": None}
    assert score_dpp_question(q, "1.20") == (4.0, "correct")
    assert score_dpp_question(q, "2") == (0.0, "wrong")
    assert score_dpp_question(q, None) == (0.0, "unanswered")


def test_score_single_choice():
    q = {"correct_answer": "b", "type": None, "has_integer_answer": False, "marks": 4, "negative": 1, "scoring": None}
    assert score_dpp_question(q, "b") == (4.0, "correct")
    assert score_dpp_question(q, "a") == (-1.0, "wrong")
