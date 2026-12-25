"""Performance dashboard v2: labels, priorities, counted mocks and mistake reasons. Pure functions, fixed rules, no AI.

Design: "Weak Areas feature design v2" canvas (rules on its board 10). Every threshold sits in RULES so it can be tuned in one place.
"""
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

RULES = {
    # A full mock counts towards unlocking the dashboard only when it was a real sitting
    "mock_min_minutes": 30,
    "mock_min_answered_pct": 40,
    # Chapter labels
    "rated_min_answers": 5,  # 5+ answered = a rated label
    "early_min_answers": 3,  # 3-4 answered = an "early read", shown lighter, never the next fix
    "weak_below": 40,
    "strong_above": 70,
    # Mastery level of a concept (topic) from its accuracy
    "mastery": [(85, "Mastered"), (60, "Solid"), (40, "Getting there"), (0, "Starting")],
    # Wins: a chapter whose recent half of answers beats the earlier half by this many points
    "win_min_answers": 6,
    "win_min_gain": 15,
    # Past-paper weightage tiers multiply the marks a chapter can win back
    "tier_weight": {"often": 1.5, "sometimes": 1.0, "rarely": 0.6, None: 1.0},
    # Mistake reasons (board 10)
    "fast_ratio": 0.5,
    "slow_ratio": 1.5,
    "silly_min_chapter_acc": 60,
    "concept_max_chapter_acc": 40,
    "late_share": 0.9,  # answered in the last 10% of the test time
    "cap_seconds": 180,  # a question over 3 minutes counts as ratio 1.5 at most
    # Mistake notebook: retry after 3 days, then 7; right twice in a row and it leaves
    "retry_days": [3, 7],
    "resolve_after_right": 2,
}

REASONS = {
    "blank": ("Left blank", "Attempt the questions you know. A blank cannot score."),
    "time": ("Ran out of time", "Do the questions you know first. Come back to the hard ones."),
    "silly": ("Silly mistake", "Read all four options before you lock your answer."),
    "guess": ("Guess", "If you are not sure, leave it blank. A blank costs 0, a wrong answer costs marks."),
    "concept": ("Did not know the concept", "This question goes into your notebook. You retry it in 3 days."),
    "unknown": ("No guess", "We cannot tell. Pick what happened."),
}


def _attempted(q: dict) -> bool:
    return q.get("user_answer") not in (None, "")


def _status(q: dict) -> Optional[str]:
    return q.get("status") or ("correct" if q.get("is_correct") else None)


def _pct(c: int, w: int) -> Optional[float]:
    return round(100.0 * c / (c + w), 1) if (c + w) else None


# ---------------------------------------------------------------------------------------------------------------------
# Counted mocks (unlock gate)
# ---------------------------------------------------------------------------------------------------------------------
def mock_check(a: dict, rules: dict = RULES) -> Tuple[bool, str]:
    """Whether a full mock counts, and the reason in plain words when it does not."""
    qs = a.get("questions") or []
    if not any(isinstance(q.get("time_spent_seconds"), int) for q in qs):
        return False, "Taken with an older app version"
    minutes = (a.get("time_taken_seconds") or 0) / 60
    if minutes < rules["mock_min_minutes"]:
        return False, f"Under {rules['mock_min_minutes']} minutes"
    answered = 100.0 * sum(1 for q in qs if _attempted(q)) / len(qs) if qs else 0
    if answered < rules["mock_min_answered_pct"]:
        return False, f"Under {rules['mock_min_answered_pct']}% answered"
    return True, "Counted"


def counted_progress(attempts: List[dict], needed: int, rules: dict = RULES) -> Dict[str, Any]:
    """Unlock progress plus the latest full mocks with why each did or did not count (the locked screen lists them).
    The same test taken twice counts once."""
    mocks = sorted((a for a in attempts if a.get("test_type") == "course"), key=lambda a: a.get("submitted_at") or datetime.min, reverse=True)
    seen, rows, done = set(), [], 0
    for a in mocks:
        ok, why = mock_check(a, rules)
        key = a.get("test_id")
        if ok and key in seen:
            ok, why = False, "Same mock taken again"
        if ok:
            seen.add(key)
            done += 1
        when = a.get("submitted_at")
        rows.append({"name": a.get("test_name") or "Full mock", "date": when.isoformat() if when else None, "counted": ok, "reason": why,
                     "minutes": round((a.get("time_taken_seconds") or 0) / 60)})
    return {"done": done, "needed": needed, "unlocked": done >= needed, "mocks": rows[:8]}


# ---------------------------------------------------------------------------------------------------------------------
# Chapters: label, weightage tier, marks lost, priority; the next best fix
# ---------------------------------------------------------------------------------------------------------------------
def label_for(answered: int, accuracy: Optional[float], rules: dict = RULES) -> Tuple[Optional[str], bool]:
    """(label, early_read). Fewer than early_min_answers answers: no label."""
    if accuracy is None or answered < rules["early_min_answers"]:
        return None, False
    label = "Weak" if accuracy < rules["weak_below"] else ("Strong" if accuracy > rules["strong_above"] else "Average")
    return label, answered < rules["rated_min_answers"]


def mastery_for(accuracy: Optional[float], rules: dict = RULES) -> Optional[str]:
    if accuracy is None:
        return None
    return next(name for floor, name in rules["mastery"] if accuracy >= floor)


def tiers_from_counts(counts: Dict[str, int]) -> Dict[str, str]:
    """Past-paper weightage: chapters ranked by how many bank questions carry a past-paper year (pyo), split into thirds."""
    ranked = sorted((c for c, n in counts.items() if n > 0), key=lambda c: -counts[c])
    if not ranked:
        return {}
    third = max(1, len(ranked) // 3)
    return {c: ("often" if i < third else "sometimes" if i < 2 * third else "rarely") for i, c in enumerate(ranked)}


def _num(*vals) -> Optional[float]:
    for v in vals:
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                continue
    return None


def question_marks(q: dict, a: dict) -> Tuple[float, float]:
    """Marks and negative of one question, from the question's own snapshot first, then the attempt.
    Tests store marks_per_question/negative_marks per question, DPTs store marks/negative."""
    mpq = _num(q.get("marks_per_question"), q.get("marks"), a.get("marks_per_question"))
    neg = _num(q.get("negative_marks"), q.get("negative"), a.get("negative_marks"))
    return (mpq if mpq is not None else 4.0), (neg or 0.0)


def chapter_rows(attempts: List[dict], meta: Dict[str, dict], names: Dict[str, Dict[str, str]], tiers: Dict[str, str], rules: dict = RULES) -> List[dict]:
    attempts = sorted(attempts, key=lambda a: a.get("submitted_at") or datetime.min)
    ch: Dict[str, dict] = defaultdict(lambda: {"c": 0, "w": 0, "s": 0, "lost": 0.0, "seq": [], "subject": "", "topics": defaultdict(lambda: [0, 0])})
    for a in attempts:
        for q in a.get("questions") or []:
            mpq, neg = question_marks(q, a)
            m = meta.get(q.get("question_id"), {})
            cid = m.get("chapter_id")
            if not cid:
                continue
            v = ch[cid]
            v["subject"] = m.get("subject_id") or v["subject"]
            st = _status(q)
            if st == "correct":
                v["c"] += 1
                v["seq"].append(1)
            elif st == "wrong":
                v["w"] += 1
                v["seq"].append(0)
                v["lost"] += mpq + neg  # marks not earned plus the negative
            elif not _attempted(q):
                v["s"] += 1
                v["lost"] += mpq
            if m.get("topic_id") and st in ("correct", "wrong"):
                v["topics"][m["topic_id"]][0 if st == "correct" else 1] += 1
    rows = []
    for cid, v in ch.items():
        answered = v["c"] + v["w"]
        acc = _pct(v["c"], v["w"])
        label, early = label_for(answered, acc, rules)
        tier = tiers.get(cid)
        topics = [{"topic_id": t, "name": names["topic"].get(t, "Concept"), "answered": c + w, "accuracy": _pct(c, w), "mastery": mastery_for(_pct(c, w), rules)}
                  for t, (c, w) in v["topics"].items() if c + w >= rules["early_min_answers"]]
        topics.sort(key=lambda t: (t["accuracy"] if t["accuracy"] is not None else 101))
        rows.append({
            "chapter_id": cid, "name": names["chapter"].get(cid, "Chapter"), "subject_id": v["subject"], "subject": names["subject"].get(v["subject"], ""),
            "answered": answered, "skipped": v["s"], "accuracy": acc, "label": label, "early_read": early, "mastery": mastery_for(acc, rules) if label else None,
            "marks_lost": round(v["lost"], 1), "tier": tier,
            "priority": round(v["lost"] * rules["tier_weight"].get(tier, 1.0) * (1 - (acc or 0) / 100), 1),
            "topics": topics[:8],
        })
    rows.sort(key=lambda r: -r["priority"])
    return rows


def next_fix(rows: List[dict]) -> Optional[dict]:
    """The rated Weak or Average chapter with the most to win back. Early reads are never the next fix."""
    for r in rows:
        if r["label"] in ("Weak", "Average") and not r["early_read"]:
            return {k: r[k] for k in ("chapter_id", "name", "subject", "accuracy", "answered", "marks_lost", "tier", "label")}
    return None


def wins(rows_attempts: List[dict], meta: Dict[str, dict], names: Dict[str, Dict[str, str]], rules: dict = RULES) -> List[dict]:
    """Chapters where the recent half of answers beats the earlier half."""
    seqs: Dict[str, List[int]] = defaultdict(list)
    for a in sorted(rows_attempts, key=lambda a: a.get("submitted_at") or datetime.min):
        for q in a.get("questions") or []:
            cid = meta.get(q.get("question_id"), {}).get("chapter_id")
            st = _status(q)
            if cid and st in ("correct", "wrong"):
                seqs[cid].append(1 if st == "correct" else 0)
    out = []
    for cid, s in seqs.items():
        if len(s) < rules["win_min_answers"]:
            continue
        h = len(s) // 2
        before, after = round(100.0 * sum(s[:h]) / h), round(100.0 * sum(s[h:]) / (len(s) - h))
        if after - before >= rules["win_min_gain"]:
            out.append({"chapter_id": cid, "name": names["chapter"].get(cid, "Chapter"), "before": before, "after": after, "gain": after - before})
    out.sort(key=lambda w: -w["gain"])
    return out[:5]


# ---------------------------------------------------------------------------------------------------------------------
# Mistakes: reason guess (7 fixed rules, board 10) and the retry schedule
# ---------------------------------------------------------------------------------------------------------------------
def suggest_reason(q: dict, typical_seconds: Optional[float], chapter_acc: Optional[float], test_seconds: Optional[int],
                   answered_at: Optional[int] = None, rules: dict = RULES) -> Tuple[str, Dict[str, Any]]:
    """(reason key, numbers for the message). The first rule that fits wins."""
    if not _attempted(q):
        return "blank", {}
    t = q.get("time_spent_seconds")
    if not isinstance(t, int) or not typical_seconds:
        return ("concept", {"acc": chapter_acc}) if chapter_acc is not None and chapter_acc < rules["concept_max_chapter_acc"] else ("unknown", {})
    ratio = min(t, rules["cap_seconds"]) / typical_seconds
    if t > rules["cap_seconds"]:
        ratio = min(ratio, rules["slow_ratio"])
    nums = {"s": t, "typ": round(typical_seconds), "acc": chapter_acc}
    if answered_at is not None and test_seconds and answered_at >= rules["late_share"] * test_seconds and ratio < rules["fast_ratio"]:
        return "time", nums
    if ratio < rules["fast_ratio"] and chapter_acc is not None:
        return ("silly" if chapter_acc >= rules["silly_min_chapter_acc"] else "guess"), nums
    if ratio > rules["slow_ratio"]:
        return "concept", nums
    if chapter_acc is not None and chapter_acc < rules["concept_max_chapter_acc"]:
        return "concept", nums
    return "unknown", nums


def after_retry(doc: dict, right: bool, now: datetime, rules: dict = RULES) -> Dict[str, Any]:
    """New fields for a notebook entry after one retry."""
    streak = (doc.get("right_streak") or 0) + 1 if right else 0
    tries = (doc.get("tries") or 0) + 1
    if streak >= rules["resolve_after_right"]:
        return {"right_streak": streak, "tries": tries, "status": "resolved", "next_retry_at": None, "last_try_at": now}
    days = rules["retry_days"][min(tries, len(rules["retry_days"]) - 1)] if right else rules["retry_days"][0]
    return {"right_streak": streak, "tries": tries, "status": "open", "next_retry_at": now + timedelta(days=days), "last_try_at": now}
