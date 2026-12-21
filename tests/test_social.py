from app.routes.social import is_postable

BASE = {"question": "Q?", "options": {"a": "1", "b": "2", "c": "3", "d": "4"}, "answer": "a", "solutions": ["s"]}


def test_plain_question_is_postable():
    assert is_postable(BASE)


def test_rejects_figures_disputes_and_long_text():
    assert not is_postable({**BASE, "question": "See {{fig1.png}}"})
    assert not is_postable({**BASE, "question": "x" * 400})
    assert not is_postable({**BASE, "answer": "a,b"})
    assert not is_postable({**BASE, "solutions": []})
    assert not is_postable({**BASE, "extra": {"solution_meta": {"dispute": {"resolved": False}}}})
