from datetime import date

from app.routes import dpp
import pytest
from fastapi import HTTPException

from app.routes.dpp import compute_streak, marking, marking_text, score_dpp_question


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


def _data(*sections):
    out = []
    for marks, neg, numerical, types, scoring in sections:
        out.append({"marks": float(marks), "negative": float(neg), "scoring": scoring, "is_numerical": numerical, "question_types": types})
    return {"sections": out}


# The Subject Test sections stored in each database (checked on the VPS 2026-12-26)
JEE_ADV = _data(
    (3, 1, False, ["Single Correct", "Comprehension Based/Passage Based"], None),
    (4, 2, False, ["Multiple Correct"], "jee_adv_multi"),
    (4, 0, True, ["Numerical Types/Integer Types", "Fill in the Blanks"], None),
    (3, 1, False, ["Match the Column"], None),
)
JEE_MAIN = _data((4, 1, False, None, None), (4, 1, True, None, None))
ONE = {
    "neet": _data((4, 1, False, None, None)),
    "mpsc-gs": _data((2, 0.5, False, None, None)),
    "mht-cet-pcm": _data((1, 0, False, None, None)),
    "mht-cet-pcb": _data((1, 0, False, None, None)),
    "police-bharti": _data((2, 0, False, None, None)),
    "scholarship-4": _data((2, 0, False, None, None)),
    "scholarship-7": _data((2, 0, False, None, None)),
    "school-1-8": _data((2, 0, False, None, None)),
}


def test_single_section_courses_take_db_marks():
    for course, data in ONE.items():
        sec = data["sections"][0]
        m = marking({"type": None}, data)
        assert m == {"marks": sec["marks"], "negative": sec["negative"], "scoring": None}, course
    assert marking_text(ONE["police-bharti"]) == "+2 / 0"
    assert marking_text(ONE["mpsc-gs"]) == "+2 / -0.5"
    assert marking_text(ONE["neet"]) == "+4 / -1"


def test_jee_main_numerical_from_db():
    assert marking({"type": None, "has_integer_answer": True}, JEE_MAIN) == {"marks": 4.0, "negative": 1.0, "scoring": None}
    assert marking({"type": None}, JEE_MAIN)["negative"] == 1.0
    assert marking_text(JEE_MAIN) == "+4 / -1"


def test_jee_advanced_by_question_type():
    assert marking({"type": "Multiple Correct"}, JEE_ADV) == {"marks": 4.0, "negative": 2.0, "scoring": "jee_adv_multi"}
    assert marking({"type": "Single Correct"}, JEE_ADV)["marks"] == 3.0
    assert marking({"type": "Numerical Types/Integer Types", "has_integer_answer": True}, JEE_ADV)["negative"] == 0.0
    assert marking({"type": "Match the Column"}, JEE_ADV) == {"marks": 3.0, "negative": 1.0, "scoring": None}
    assert marking({"type": "Something new"}, JEE_ADV)["marks"] == 3.0  # unknown type: first section
    assert marking_text(JEE_ADV) == "+3 / -1 (varies by question type)"


def test_no_db_marks_refuses():
    with pytest.raises(HTTPException):
        marking({"type": None}, None)
    assert marking_text(None) == ""


def test_score_numeric_without_type_compares_by_value():
    q = {"correct_answer": "1.2", "type": None, "has_integer_answer": True, "marks": 4, "negative": 0, "scoring": None}
    assert score_dpp_question(q, "1.20") == (4.0, "correct")
    assert score_dpp_question(q, "2") == (0.0, "wrong")
    assert score_dpp_question(q, None) == (0.0, "unanswered")


def test_score_single_choice():
    q = {"correct_answer": "b", "type": None, "has_integer_answer": False, "marks": 4, "negative": 1, "scoring": None}
    assert score_dpp_question(q, "b") == (4.0, "correct")
    assert score_dpp_question(q, "a") == (-1.0, "wrong")
