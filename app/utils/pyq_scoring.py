"""
Server-side scoring for previous-year papers (pyq_questions / pyq_papers).

Rules (see emt-dev-data/pyq-papers/APP-BACKEND-SPEC.md, section 5):
- is_scored=False questions contribute nothing (not right, wrong or unanswered).
- Unanswered = 0, no negative marking.
- A section with attempt_limit N counts only the first N answered questions of
  that section (by q_no). Extra answers are ignored.
- `scoring` tags: any_of, range, jee_adv_multi, jee_adv_multi_per_option,
  partial_amount_unspecified, jee_adv_matrix_row, option_marks.
- The paper's max_score is used as stored; it is never recomputed here.
"""

from collections import OrderedDict
from typing import Any, Dict, List, Optional, Tuple

from app.utils.grading import (
    STATUS_CORRECT,
    STATUS_PARTIAL,
    STATUS_UNANSWERED,
    STATUS_WRONG,
    TYPE_MULTIPLE_CORRECT,
    _is_blank,
    _option_set,
    answers_match,
    score_question,
)

STATUS_NOT_COUNTED = "not_counted"
STATUS_IGNORED = "ignored"  # answered beyond a section's attempt_limit


def _num(value: Any) -> Optional[float]:
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _same_value(user: Any, expected: Any) -> bool:
    """Numbers compare by value ("1.20" == "1.2"); other values compare as trimmed, case-insensitive text."""
    u, e = _num(user), _num(expected)
    if u is not None and e is not None:
        return abs(u - e) < 1e-9
    return str(user).strip().lower() == str(expected).strip().lower()


def _is_numeric_question(q: dict) -> bool:
    qtype = q.get("type") or ""
    return bool(q.get("has_integer_answer")) or "umerical" in qtype


def score_pyq_question(q: dict, user_answer: Optional[str]) -> Tuple[float, str]:
    """Return (marks_awarded, status) for one pyq question and the student's answer."""
    if not q.get("is_scored", True):
        return 0.0, STATUS_NOT_COUNTED
    if _is_blank(user_answer):
        return 0.0, STATUS_UNANSWERED

    answer = q.get("answer")
    marks = float(q.get("marks") or 0)
    negative = float(q.get("negative_marks") or 0)
    scoring = q.get("scoring")
    wrong = (-negative, STATUS_WRONG)

    if scoring == "option_marks":
        table = q.get("option_marks") or {}
        got = float(table.get(str(user_answer).strip(), 0) or 0)
        if got > 0:
            return got, (STATUS_CORRECT if str(user_answer).strip() == str(answer).strip() else STATUS_PARTIAL)
        return wrong

    if scoring == "range":
        value = _num(user_answer)
        for pair in q.get("answer_range") or []:
            if value is not None and len(pair) == 2 and float(pair[0]) <= value <= float(pair[1]):
                return marks, STATUS_CORRECT
        return wrong

    if scoring == "any_of":
        for accepted in (q.get("accepted_answers") or [answer]):
            if _same_value(user_answer, accepted):
                return marks, STATUS_CORRECT
        return wrong

    if scoring == "jee_adv_multi":
        return score_question(user_answer, answer, marks, negative, TYPE_MULTIPLE_CORRECT, False, "jee_adv_multi")

    if scoring in ("jee_adv_multi_per_option", "partial_amount_unspecified"):
        chosen, correct = _option_set(user_answer), _option_set(answer)
        if not chosen:
            return 0.0, STATUS_UNANSWERED
        if not correct:
            return wrong
        if chosen == correct:
            return marks, STATUS_CORRECT
        if chosen < correct:
            # per option: +1 for each correct option chosen; amount not stated: no marks, no penalty
            partial = float(len(chosen)) if scoring == "jee_adv_multi_per_option" else 0.0
            return min(partial, max(marks - 1, 0.0)), STATUS_PARTIAL
        return wrong

    if scoring == "jee_adv_matrix_row":
        if _same_value(user_answer, answer):
            return marks, STATUS_CORRECT
        return wrong

    if _is_numeric_question(q):
        return (marks, STATUS_CORRECT) if _same_value(user_answer, answer) else wrong

    qtype = q.get("type")
    # NEET / JEE Main keep the original rule when the question has no type; typed questions use tolerant matching
    return score_question(user_answer, answer, marks, negative, qtype, q.get("has_integer_answer"), None)


def _section_map(paper: dict) -> Dict[str, dict]:
    return {s.get("name"): s for s in (paper.get("sections") or [])}


def score_attempt(paper: dict, questions: List[dict], answers: Dict[str, Optional[str]]) -> dict:
    """Score a whole attempt.

    `answers` maps question id -> the student's answer. Returns the totals and a
    per-question result list. Only the first `attempt_limit` answered questions of
    a limited section count.
    """
    sections = _section_map(paper)
    ordered = sorted(questions, key=lambda q: q.get("q_no") or 0)
    answered_in_section: Dict[str, int] = {}
    results: List[dict] = []
    per_section: "OrderedDict[str, dict]" = OrderedDict()
    per_subject: "OrderedDict[str, dict]" = OrderedDict()

    totals = {"score": 0.0, "correct": 0, "wrong": 0, "partial": 0, "unanswered": 0, "not_counted": 0, "ignored": 0}

    for q in ordered:
        section_name = q.get("section")
        limit = (sections.get(section_name) or {}).get("attempt_limit")
        user_answer = answers.get(q["id"])
        marks_awarded, status = score_pyq_question(q, user_answer)

        counted = status not in (STATUS_NOT_COUNTED, STATUS_UNANSWERED)
        if counted and limit:
            used = answered_in_section.get(section_name, 0)
            if used >= limit:
                marks_awarded, status = 0.0, STATUS_IGNORED
            else:
                answered_in_section[section_name] = used + 1

        results.append({
            "question_id": q["id"],
            "q_no": q.get("q_no"),
            "section": section_name,
            "subject_name": q.get("subject_name"),
            "user_answer": user_answer,
            "correct_answer": q.get("answer"),
            "marks_awarded": marks_awarded,
            "status": status,
            "is_scored": bool(q.get("is_scored", True)),
        })

        key = {"correct": "correct", "wrong": "wrong", "partial": "partial", "unanswered": "unanswered",
               STATUS_NOT_COUNTED: "not_counted", STATUS_IGNORED: "ignored"}[status]
        totals[key] += 1
        totals["score"] += marks_awarded

        for bucket, name in ((per_section, section_name), (per_subject, q.get("subject_name"))):
            if name is None:
                continue
            row = bucket.setdefault(name, {"name": name, "score": 0.0, "max": 0.0, "_scored": []})
            row["score"] += marks_awarded
            if q.get("is_scored", True):
                row["_scored"].append(float(q.get("marks") or 0))

    # Section / subject maximum: marks of scored questions, limited to the best N for sections with attempt_limit
    def finish(bucket, limits):
        rows = []
        for name, row in bucket.items():
            marks_list = sorted(row.pop("_scored"), reverse=True)
            limit = limits.get(name)
            row["max"] = sum(marks_list[:limit] if limit else marks_list)
            row["score"] = round(row["score"], 2)
            rows.append(row)
        return rows

    section_rows = finish(per_section, {n: s.get("attempt_limit") for n, s in sections.items()})
    # a subject's max is the sum of its sections' max
    subject_max: Dict[str, float] = {}
    for q_section in section_rows:
        subject = next((r["subject_name"] for r in results if r["section"] == q_section["name"] and r["subject_name"]), None)
        if subject:
            subject_max[subject] = subject_max.get(subject, 0.0) + q_section["max"]
    subject_rows = []
    for name, row in per_subject.items():
        row.pop("_scored", None)
        row["score"] = round(row["score"], 2)
        row["max"] = subject_max.get(name, 0.0)
        subject_rows.append(row)

    # Unanswered in a limited section: only as many as the student could still have answered
    for name, section in sections.items():
        limit = section.get("attempt_limit")
        if not limit:
            continue
        scored_total = sum(1 for r in results if r["section"] == name and r["is_scored"])
        possible = min(limit, scored_total)
        answered = answered_in_section.get(name, 0)
        in_section_unanswered = sum(1 for r in results if r["section"] == name and r["status"] == STATUS_UNANSWERED)
        over_count = max(in_section_unanswered - max(possible - answered, 0), 0)
        totals["unanswered"] -= over_count

    max_score = float(paper.get("max_score") or 0)
    score = round(totals["score"], 2)
    return {
        "score": score,
        "max_score": max_score,
        "percentage": round(score / max_score * 100, 2) if max_score > 0 else 0.0,
        "correct_count": totals["correct"],
        "wrong_count": totals["wrong"],
        "partial_count": totals["partial"],
        "unanswered": totals["unanswered"],
        "not_counted": totals["not_counted"],
        "per_section": section_rows,
        "per_subject": subject_rows,
        "results": results,
    }
