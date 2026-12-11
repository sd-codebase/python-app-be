from app.utils.pyq_scoring import score_attempt, score_pyq_question


def q(**kw):
    base = {"id": "q", "q_no": 1, "section": "S", "subject_name": "Physics", "type": "Single Correct",
            "answer": "b", "marks": 4, "negative_marks": 1, "is_scored": True, "scoring": None}
    base.update(kw)
    return base


def test_single_correct_wrong_blank():
    assert score_pyq_question(q(), "b") == (4.0, "correct")
    assert score_pyq_question(q(), "a") == (-1.0, "wrong")
    assert score_pyq_question(q(), None) == (0.0, "unanswered")
    assert score_pyq_question(q(), "") == (0.0, "unanswered")


def test_not_scored_gives_nothing_even_when_answered():
    assert score_pyq_question(q(is_scored=False, answer=""), "a") == (0.0, "not_counted")


def test_untyped_neet_and_mpsc_keys():
    assert score_pyq_question(q(type=None, answer="3"), "3") == (4.0, "correct")
    assert score_pyq_question(q(type=None, answer="3"), "2") == (-1.0, "wrong")


def test_numerical_compares_by_value():
    n = q(type="Numerical", has_integer_answer=True, answer="1.2", negative_marks=0)
    assert score_pyq_question(n, "1.20") == (4.0, "correct")
    assert score_pyq_question(n, "1.3") == (0.0, "wrong")


def test_range_and_any_of():
    r = q(type="Numerical Types/Integer Types", scoring="range", answer="1.2", answer_range=[[1.15, 1.25]], negative_marks=0)
    assert score_pyq_question(r, "1.18") == (4.0, "correct")
    assert score_pyq_question(r, "1.3") == (0.0, "wrong")
    a = q(type=None, scoring="any_of", answer="a, c", accepted_answers=["a", "c"])
    assert score_pyq_question(a, "c") == (4.0, "correct")
    assert score_pyq_question(a, "b") == (-1.0, "wrong")


def test_jee_adv_multi_partial():
    m = q(type="Multiple Correct", scoring="jee_adv_multi", answer="a, b, c", negative_marks=2)
    assert score_pyq_question(m, "a, b, c") == (4.0, "correct")
    assert score_pyq_question(m, "a, b") == (2.0, "partial")
    assert score_pyq_question(m, "a, d") == (-2.0, "wrong")


def test_per_option_and_unspecified():
    p = q(type="Multiple Correct", scoring="jee_adv_multi_per_option", answer="a, b, c", marks=4, negative_marks=2)
    assert score_pyq_question(p, "a") == (1.0, "partial")
    assert score_pyq_question(p, "a, b, c") == (4.0, "correct")
    u = q(type="Multiple Correct", scoring="partial_amount_unspecified", answer="a, b", marks=3, negative_marks=0)
    assert score_pyq_question(u, "a") == (0.0, "partial")
    assert score_pyq_question(u, "a, b") == (3.0, "correct")


def test_option_marks_mpsc():
    o = q(type=None, scoring="option_marks", answer="3", marks=2.5, negative_marks=0, option_marks={"1": 0, "2": 1.5, "3": 2.5, "4": 1})
    assert score_pyq_question(o, "3") == (2.5, "correct")
    assert score_pyq_question(o, "2") == (1.5, "partial")
    assert score_pyq_question(o, "1") == (0.0, "wrong")


def test_attempt_limit_counts_first_answered_only():
    paper = {"max_score": 20, "sections": [{"name": "B", "attempt_limit": 2, "marks": 4, "negative_marks": 0}]}
    qs = [q(id=f"q{i}", q_no=i, section="B", negative_marks=0, answer="a") for i in range(1, 5)]
    out = score_attempt(paper, qs, {"q1": "a", "q2": "a", "q3": "a", "q4": "a"})
    assert out["score"] == 8.0
    assert out["correct_count"] == 2
    assert [r["status"] for r in out["results"]] == ["correct", "correct", "ignored", "ignored"]
    assert out["unanswered"] == 0


def test_limited_section_unanswered_does_not_count_unused_extras():
    paper = {"max_score": 8, "sections": [{"name": "B", "attempt_limit": 2, "marks": 4, "negative_marks": 0}]}
    qs = [q(id=f"q{i}", q_no=i, section="B", negative_marks=0, answer="a") for i in range(1, 5)]
    out = score_attempt(paper, qs, {"q1": "a"})
    assert out["unanswered"] == 1  # student could still have answered 1 more of the allowed 2


def test_totals_and_max_score_from_paper():
    paper = {"max_score": 100, "sections": []}
    qs = [q(id="a", q_no=1), q(id="b", q_no=2, is_scored=False, answer="")]
    out = score_attempt(paper, qs, {"a": "b", "b": "c"})
    assert out["score"] == 4.0
    assert out["max_score"] == 100.0
    assert out["not_counted"] == 1
    assert out["per_subject"][0]["max"] == 4.0
