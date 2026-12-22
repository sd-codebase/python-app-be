"""Performance dashboard numbers, worked out from a student's own submitted attempts (pure functions, no database).

An attempt is the stored test_attempts document: questions[{question_id, status, user_answer, marks_awarded, time_spent_seconds?}],
negative_marks, score, max_score, test_type, submitted_at. `meta` maps question_id -> {subject_id, chapter_id, difficulty}.
Time numbers only use questions that carry time_spent_seconds (attempts made with a newer app).
"""
from collections import defaultdict
from typing import Any, Dict, List, Optional

NEEDED_MOCKS_DEFAULT = 3
MIN_CHAPTER_QUESTIONS = 5  # a chapter needs this many attempted questions before it is called strong or weak


def _attempted(q: dict) -> bool:
    return q.get("user_answer") not in (None, "")


def _has_time(q: dict) -> bool:
    return isinstance(q.get("time_spent_seconds"), int)


def mock_progress(attempts: List[dict], needed: int = NEEDED_MOCKS_DEFAULT) -> Dict[str, Any]:
    """Full mocks made with the time-tracking app count towards unlocking."""
    done = sum(1 for a in attempts if a.get("test_type") == "course" and any(_has_time(q) for q in a.get("questions", [])))
    return {"done": done, "needed": needed, "unlocked": done >= needed}


def _acc(correct: int, wrong: int) -> Optional[float]:
    return round(100.0 * correct / (correct + wrong), 1) if (correct + wrong) else None


def compute(attempts: List[dict], meta: Dict[str, dict], names: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    attempts = sorted(attempts, key=lambda a: a.get("submitted_at") or 0)

    totals = {"questions": 0, "attempted": 0, "correct": 0, "wrong": 0, "negative_marks_lost": 0.0}
    time_total = 0
    time_count = 0
    time_correct = [0, 0]
    time_wrong = [0, 0]
    by_subject = defaultdict(lambda: {"questions": 0, "attempted": 0, "correct": 0, "wrong": 0, "sec": 0, "timed": 0})
    by_chapter = defaultdict(lambda: {"attempted": 0, "correct": 0, "wrong": 0})
    by_diff = defaultdict(lambda: {"attempted": 0, "correct": 0, "wrong": 0})
    quick_wrong = 0  # wrong answers given in under 15 seconds: likely guesses
    slow_correct = 0  # correct answers that took over 2 minutes

    for a in attempts:
        neg = float(a.get("negative_marks") or 0)
        for q in a.get("questions", []):
            m = meta.get(q.get("question_id"), {})
            status = q.get("status") or ("correct" if q.get("is_correct") else None)
            att = _attempted(q)
            totals["questions"] += 1
            sub = by_subject[m.get("subject_id") or "unknown"]
            sub["questions"] += 1
            if att:
                totals["attempted"] += 1
                sub["attempted"] += 1
            if status == "correct":
                totals["correct"] += 1
                sub["correct"] += 1
            elif status == "wrong":
                totals["wrong"] += 1
                sub["wrong"] += 1
                totals["negative_marks_lost"] += neg
            if att and m.get("chapter_id"):
                ch = by_chapter[m["chapter_id"]]
                ch["attempted"] += 1
                ch["correct"] += status == "correct"
                ch["wrong"] += status == "wrong"
            if att and m.get("difficulty") is not None:
                d = by_diff[int(m["difficulty"])]
                d["attempted"] += 1
                d["correct"] += status == "correct"
                d["wrong"] += status == "wrong"
            if _has_time(q):
                t = q["time_spent_seconds"]
                time_total += t
                time_count += 1
                sub["sec"] += t
                sub["timed"] += 1
                if status == "correct":
                    time_correct[0] += t
                    time_correct[1] += 1
                    slow_correct += t > 120
                elif status == "wrong":
                    time_wrong[0] += t
                    time_wrong[1] += 1
                    quick_wrong += t < 15

    subjects = []
    for sid, v in by_subject.items():
        if sid == "unknown" and not v["attempted"]:
            continue
        subjects.append({
            "subject_id": sid, "name": names["subject"].get(sid, "Other"),
            "questions": v["questions"], "attempted": v["attempted"], "correct": v["correct"], "wrong": v["wrong"],
            "accuracy": _acc(v["correct"], v["wrong"]),
            "avg_seconds": round(v["sec"] / v["timed"], 1) if v["timed"] else None,
        })
    subjects.sort(key=lambda s: s["name"])

    chapters = [
        {"chapter_id": cid, "name": names["chapter"].get(cid, "Chapter"), "attempted": v["attempted"], "accuracy": _acc(v["correct"], v["wrong"])}
        for cid, v in by_chapter.items() if v["attempted"] >= MIN_CHAPTER_QUESTIONS
    ]
    ranked = sorted((c for c in chapters if c["accuracy"] is not None), key=lambda c: (c["accuracy"], -c["attempted"]))
    weakest = ranked[:5]
    strongest = [c for c in reversed(ranked) if c not in weakest][:5]

    difficulty = [{"level": k, "attempted": v["attempted"], "accuracy": _acc(v["correct"], v["wrong"])} for k, v in sorted(by_diff.items())]

    mocks = [a for a in attempts if a.get("test_type") == "course"][-10:]
    trend = [{"date": a["submitted_at"].isoformat() if a.get("submitted_at") else None, "score": a.get("score"), "max_score": a.get("max_score"),
              "percentage": a.get("percentage")} for a in mocks]

    return {
        "overall": {
            "tests": len(attempts), "questions": totals["questions"], "attempted": totals["attempted"],
            "attempt_rate": round(100.0 * totals["attempted"] / totals["questions"], 1) if totals["questions"] else None,
            "accuracy": _acc(totals["correct"], totals["wrong"]),
            "negative_marks_lost": round(totals["negative_marks_lost"], 2),
            "avg_seconds_per_question": round(time_total / time_count, 1) if time_count else None,
        },
        "time": {
            "avg_seconds_correct": round(time_correct[0] / time_correct[1], 1) if time_correct[1] else None,
            "avg_seconds_wrong": round(time_wrong[0] / time_wrong[1], 1) if time_wrong[1] else None,
            "quick_wrong": quick_wrong, "slow_correct": slow_correct,
        },
        "subjects": subjects,
        "weakest_chapters": weakest,
        "strongest_chapters": strongest,
        "difficulty": difficulty,
        "mock_trend": trend,
    }
