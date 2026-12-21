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


def test_spread_rotates_subjects_and_chapters_without_repeats():
    from app.routes.social import spread

    groups = {("p", "c1"): ["a", "b"], ("p", "c2"): ["c"], ("m", "c3"): ["d", "e", "f"]}
    ids = spread({k: list(v) for k, v in groups.items()}, 100)
    assert sorted(ids) == ["a", "b", "c", "d", "e", "f"]
    subject = {i: k[0] for k, v in groups.items() for i in v}
    assert {subject[ids[0]], subject[ids[1]]} == {"p", "m"}
    assert "c" in ids[:4]  # the second chapter of p comes before the first chapter repeats
