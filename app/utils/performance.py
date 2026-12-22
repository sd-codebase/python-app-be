"""Performance dashboard numbers, worked out from a student's own submitted attempts (pure functions, no database).

An attempt is the stored test_attempts document: questions[{question_id, status, user_answer, marks_awarded, time_spent_seconds?}],
negative_marks, score, max_score, test_type, submitted_at. `meta` maps question_id -> {subject_id, chapter_id, topic_id, difficulty}. A concept is a topic inside a chapter.
Time numbers only use questions that carry time_spent_seconds (attempts made with a newer app).
"""
from collections import defaultdict
from typing import Any, Dict, List, Optional

NEEDED_MOCKS_DEFAULT = 3
MIN_CONCEPT_QUESTIONS = 3  # a concept (topic) needs this many attempted questions before it is called strong or weak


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
    by_topic = defaultdict(lambda: {"attempted": 0, "correct": 0, "wrong": 0})
    by_diff = defaultdict(lambda: {"attempted": 0, "correct": 0, "wrong": 0})
    topic_chapter: Dict[str, str] = {}
    topic_subject: Dict[str, str] = {}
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
            if att and m.get("topic_id"):
                topic_chapter[m["topic_id"]] = m.get("chapter_id") or ""
                topic_subject[m["topic_id"]] = m.get("subject_id") or ""
                ch = by_topic[m["topic_id"]]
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

    concepts = [
        {"topic_id": tid, "name": names["topic"].get(tid, "Concept"), "chapter": names["chapter"].get(topic_chapter.get(tid, ""), ""),
         "subject": names["subject"].get(topic_subject.get(tid, ""), ""), "attempted": v["attempted"], "accuracy": _acc(v["correct"], v["wrong"])}
        for tid, v in by_topic.items() if v["attempted"] >= MIN_CONCEPT_QUESTIONS
    ]
    ranked = sorted((c for c in concepts if c["accuracy"] is not None), key=lambda c: (c["accuracy"], -c["attempted"]))
    weakest = ranked[:5]
    strongest = [c for c in reversed(ranked) if c not in weakest][:5]

    difficulty = [{"level": k, "attempted": v["attempted"], "accuracy": _acc(v["correct"], v["wrong"])} for k, v in sorted(by_diff.items())]

    mocks = [a for a in attempts if a.get("test_type") == "course"][-10:]
    trend = [{"date": a["submitted_at"].isoformat() if a.get("submitted_at") else None, "score": a.get("score"), "max_score": a.get("max_score"),
              "percentage": a.get("percentage")} for a in mocks]

    overall = {
        "tests": len(attempts), "attempt_rate": round(100.0 * totals["attempted"] / totals["questions"], 1) if totals["questions"] else None,
        "accuracy": _acc(totals["correct"], totals["wrong"]), "negative_marks_lost": round(totals["negative_marks_lost"], 2),
    }
    plan = build_plan(overall, subjects, weakest, difficulty, quick_wrong, slow_correct)

    return {
        "plan": plan,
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
        "weakest_concepts": weakest,
        "strongest_concepts": strongest,
        "difficulty": difficulty,
        "mock_trend": trend,
    }


def build_plan(overall: dict, subjects: List[dict], weakest: List[dict], difficulty: List[dict], quick_wrong: int, slow_correct: int) -> List[dict]:
    """A short, ordered improvement plan from the numbers. Rules only. Each step: {kind, title, detail, topic_id?}."""
    steps: List[dict] = []
    for c in weakest[:3]:
        where = ", ".join(x for x in (c.get("chapter"), c.get("subject")) if x)
        steps.append({
            "kind": "concept", "topic_id": c["topic_id"],
            "title": f"Revise the concept: {c['name']}",
            "detail": (f"From {where}. " if where else "") + f"You get {c['accuracy']}% of these right. Go through the concept once from your textbook, solve 10 questions on it"
                      + (f" (take a test of {c['chapter']} and focus on them)" if c.get("chapter") else "") + ", then read the solution of every wrong one.",
        })
    scored = [s for s in subjects if s.get("accuracy") is not None and s["attempted"] >= 10]
    if len(scored) >= 2:
        low = min(scored, key=lambda s: s["accuracy"])
        high = max(scored, key=lambda s: s["accuracy"])
        if high["accuracy"] - low["accuracy"] >= 10:
            steps.append({"kind": "subject", "title": f"Take a subject test in {low['name']}",
                          "detail": f"{low['name']} is at {low['accuracy']}% against {high['accuracy']}% in {high['name']}. Lifting it is the quickest way to raise your total."})
    easy = next((d for d in difficulty if d["level"] == 1 and d["accuracy"] is not None and d["attempted"] >= 10), None)
    if easy and easy["accuracy"] < 70:
        steps.append({"kind": "basics", "title": "Fix the basics first",
                      "detail": f"You get only {easy['accuracy']}% of the easiest questions right. Revise the basics of your weak concepts before attempting harder questions."})
    rate = overall.get("attempt_rate")
    if rate is not None and rate < 60:
        steps.append({"kind": "attempt", "title": "Attempt more questions",
                      "detail": f"You attempted {rate}% of the questions. In a mock, answer the ones you know first, then come back to the rest."})
    if overall.get("negative_marks_lost", 0) >= 10 or quick_wrong >= 5:
        steps.append({"kind": "guess", "title": "Cut down guesses",
                      "detail": f"You lost {overall.get('negative_marks_lost', 0)} marks to wrong answers" + (f", and {quick_wrong} wrong answers came in under 15 seconds" if quick_wrong else "") + ". Skip a question when you are not fairly sure."})
    if slow_correct >= 5:
        steps.append({"kind": "speed", "title": "Practise speed",
                      "detail": f"{slow_correct} right answers took over 2 minutes. Do timed chapter tests to bring that down."})
    steps = steps[:5]  # keep the plan short enough to act on
    steps.append({"kind": "mock", "title": "Take a full mock every week",
                  "detail": "Compare each one with the last, and revisit the concepts above after every mock."})
    return steps


# ---------------------------------------------------------------------------------------------------------------------------
# Extra metrics for the web dashboard only (GET /performance/me?view=web). The mobile screen does not ask for them.
# ---------------------------------------------------------------------------------------------------------------------------
TIME_BUCKETS = [("Under 30 s", 0, 30), ("30 to 60 s", 30, 60), ("1 to 2 min", 60, 120), ("Over 2 min", 120, 10 ** 9)]


def _status(q: dict) -> Optional[str]:
    return q.get("status") or ("correct" if q.get("is_correct") else None)


def _pct(correct: int, wrong: int) -> Optional[float]:
    return _acc(correct, wrong)


def web_extras(attempts: List[dict], meta: Dict[str, dict], names: Dict[str, Dict[str, str]]) -> Dict[str, Any]:
    attempts = sorted(attempts, key=lambda a: a.get("submitted_at") or 0)

    # --- per test: accuracy and attempt rate, activity by week and type
    per_test, by_type, days, weeks = [], defaultdict(int), set(), defaultdict(int)
    for a in attempts:
        qs = a.get("questions", [])
        c = sum(1 for q in qs if _status(q) == "correct")
        w = sum(1 for q in qs if _status(q) == "wrong")
        att = sum(1 for q in qs if _attempted(q))
        when = a.get("submitted_at")
        by_type[a.get("test_type") or "other"] += 1
        if when:
            days.add(when.date().isoformat())
            monday = (when.date().toordinal() - when.date().weekday())
            weeks[monday] += 1
        per_test.append({
            "date": when.isoformat() if when else None, "name": a.get("test_name") or a.get("name"), "type": a.get("test_type"),
            "accuracy": _pct(c, w), "attempt_rate": round(100.0 * att / len(qs), 1) if qs else None, "percentage": a.get("percentage"),
        })
    from datetime import date
    last_weeks = sorted(weeks)[-8:]
    activity = {
        "tests": len(attempts), "active_days": len(days),
        "questions": sum(len(a.get("questions", [])) for a in attempts),
        "by_type": dict(by_type),
        "tests_by_week": [{"week_start": date.fromordinal(k).isoformat(), "tests": weeks[k]} for k in last_weeks],
    }

    # --- mock summary
    pcts = [a.get("percentage") for a in attempts if a.get("test_type") == "course" and isinstance(a.get("percentage"), (int, float))]
    mock = {"count": len(pcts)}
    if pcts:
        mean = sum(pcts) / len(pcts)
        last3 = pcts[-3:]
        mock.update({
            "best": round(max(pcts), 1), "average": round(mean, 1), "latest": round(pcts[-1], 1),
            "change_vs_previous": round(pcts[-1] - pcts[-2], 1) if len(pcts) >= 2 else None,
            "consistency_spread": round((sum((p - mean) ** 2 for p in pcts) / len(pcts)) ** 0.5, 1),
            "recent_average": round(sum(last3) / len(last3), 1),
        })

    # --- walk every question once
    sub = defaultdict(lambda: {"att": 0, "q": 0, "c": 0, "w": 0, "sec": 0, "timed": 0, "diff": defaultdict(lambda: [0, 0])})
    chap = defaultdict(lambda: {"att": 0, "c": 0, "w": 0, "sec": 0, "timed": 0, "subject": ""})
    bucket = {b[0]: [0, 0, 0] for b in TIME_BUCKETS}  # attempted, correct, wrong
    topic_seq: Dict[str, List[int]] = defaultdict(list)  # 1 correct, 0 wrong, in time order
    topic_info: Dict[str, dict] = {}
    quick_wrong = wrong_total = unattempted_timed = 0
    for a in attempts:
        neg = float(a.get("negative_marks") or 0)
        for q in a.get("questions", []):
            m = meta.get(q.get("question_id"), {})
            st = _status(q)
            sid = m.get("subject_id") or "unknown"
            s = sub[sid]
            s["q"] += 1
            if _attempted(q):
                s["att"] += 1
            if st == "correct":
                s["c"] += 1
            elif st == "wrong":
                s["w"] += 1
                wrong_total += 1
            if m.get("difficulty") is not None and st in ("correct", "wrong"):
                dd = s["diff"][int(m["difficulty"])]
                dd[0] += st == "correct"
                dd[1] += st == "wrong"
            cid = m.get("chapter_id")
            if cid and _attempted(q):
                ch = chap[cid]
                ch["subject"] = sid
                ch["att"] += 1
                ch["c"] += st == "correct"
                ch["w"] += st == "wrong"
            tid = m.get("topic_id")
            if tid and st in ("correct", "wrong"):
                topic_seq[tid].append(1 if st == "correct" else 0)
                topic_info[tid] = {"chapter": m.get("chapter_id") or "", "subject": sid}
            if _has_time(q):
                t = q["time_spent_seconds"]
                s["sec"] += t
                s["timed"] += 1
                if cid and _attempted(q):
                    chap[cid]["sec"] += t
                    chap[cid]["timed"] += 1
                if _attempted(q):
                    for label, lo, hi in TIME_BUCKETS:
                        if lo <= t < hi:
                            bucket[label][0] += 1
                            bucket[label][1] += st == "correct"
                            bucket[label][2] += st == "wrong"
                            break
                if st == "wrong" and t < 15:
                    quick_wrong += 1
                if not _attempted(q):
                    unattempted_timed += 1

    subjects = []
    for sid, s in sub.items():
        if sid == "unknown" and not s["att"]:
            continue
        subjects.append({
            "subject_id": sid, "name": names["subject"].get(sid, "Other"), "questions": s["q"], "attempted": s["att"],
            "skip_rate": round(100.0 * (s["q"] - s["att"]) / s["q"], 1) if s["q"] else None,
            "accuracy": _pct(s["c"], s["w"]), "avg_seconds": round(s["sec"] / s["timed"], 1) if s["timed"] else None,
            "by_difficulty": [{"level": k, "accuracy": _pct(v[0], v[1]), "attempted": v[0] + v[1]} for k, v in sorted(s["diff"].items())],
        })
    subjects.sort(key=lambda x: x["name"])

    chapters = [
        {"name": names["chapter"].get(cid, "Chapter"), "subject": names["subject"].get(v["subject"], ""), "attempted": v["att"],
         "accuracy": _pct(v["c"], v["w"]), "avg_seconds": round(v["sec"] / v["timed"], 1) if v["timed"] else None}
        for cid, v in chap.items() if v["att"] >= 5
    ]
    chapters.sort(key=lambda c: (c["accuracy"] if c["accuracy"] is not None else 101, -c["attempted"]))

    improving, declining = [], []
    for tid, seq in topic_seq.items():
        if len(seq) < 6:
            continue
        half = len(seq) // 2
        first, second = 100.0 * sum(seq[:half]) / half, 100.0 * sum(seq[half:]) / (len(seq) - half)
        item = {"name": names["topic"].get(tid, "Concept"), "chapter": names["chapter"].get(topic_info[tid]["chapter"], ""),
                "subject": names["subject"].get(topic_info[tid]["subject"], ""), "attempted": len(seq), "earlier": round(first), "recent": round(second)}
        if second - first >= 15:
            improving.append(item)
        elif first - second >= 15:
            declining.append(item)
    improving.sort(key=lambda i: i["earlier"] - i["recent"])
    declining.sort(key=lambda i: i["recent"] - i["earlier"])

    time_buckets = [{"label": l, "attempted": v[0], "accuracy": _pct(v[1], v[2])} for l, v in bucket.items()]
    return {
        "activity": activity, "mock_summary": mock, "test_trend": per_test[-20:], "subjects_detail": subjects,
        "chapters": chapters[:30], "improving_concepts": improving[:5], "declining_concepts": declining[:5],
        "time_buckets": time_buckets,
        "guessing": {"quick_wrong": quick_wrong, "share_of_wrong": round(100.0 * quick_wrong / wrong_total, 1) if wrong_total else None,
                     "skipped_after_time": unattempted_timed},
    }


# ---------------------------------------------------------------------------------------------
# Full dashboard metrics (admin preview and the student web dashboard). Every number is computed from
# the student's own attempts. Nothing here is a target, a goal or an estimate we do not store.
# ---------------------------------------------------------------------------------------------
def _quantile(sorted_vals: List[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def full_dashboard(attempts: List[dict], meta: Dict[str, dict], names: Dict[str, Dict[str, str]], syllabus_chapters: int = 0) -> Dict[str, Any]:
    from datetime import date, timedelta

    attempts = sorted(attempts, key=lambda a: a.get("submitted_at") or 0)
    sname = lambda sid: names["subject"].get(sid, "Other")
    cname = lambda cid: names["chapter"].get(cid, "Chapter")

    # ---- per full mock: result, time, subject split, chapter accuracy
    mocks, chap_by_mock = [], []
    for a in attempts:
        qs = a.get("questions", [])
        # A real sitting only: a "mock" with most questions left blank is not a mock
        if a.get("test_type") != "course" or not qs or sum(1 for q in qs if _attempted(q)) < 0.5 * len(qs):
            continue
        mpq, neg = float(a.get("marks_per_question") or 4), float(a.get("negative_marks") or 0)
        right = sum(1 for q in qs if _status(q) == "correct")
        wrong = sum(1 for q in qs if _status(q) == "wrong")
        subs: Dict[str, dict] = defaultdict(lambda: {"c": 0, "w": 0, "s": 0, "sec": 0})
        chap: Dict[str, List[int]] = defaultdict(lambda: [0, 0])
        for q in qs:
            m = meta.get(q.get("question_id"), {})
            sid, cid, st = m.get("subject_id") or "unknown", m.get("chapter_id"), _status(q)
            s = subs[sid]
            s["c"] += st == "correct"
            s["w"] += st == "wrong"
            s["s"] += not _attempted(q)
            if _has_time(q):
                s["sec"] += q["time_spent_seconds"]
            if cid and st in ("correct", "wrong"):
                chap[cid][0] += st == "correct"
                chap[cid][1] += st == "wrong"
        total_sec = sum(s["sec"] for s in subs.values()) or 0
        when = a.get("submitted_at")
        mocks.append({
            "name": a.get("test_name"), "date": when.isoformat() if when else None, "score": a.get("score"), "max_score": a.get("max_score"),
            "percentage": a.get("percentage"), "right": right, "wrong": wrong, "skipped": len(qs) - right - wrong, "questions": len(qs),
            "time_minutes": round((a.get("time_taken_seconds") or 0) / 60), "limit_minutes": a.get("time_limit_minutes"),
            "marks_per_question": mpq, "negative_per_wrong": neg,
            "negative_marks": round(wrong * neg, 1), "marks_not_earned_wrong": round(wrong * mpq, 1), "marks_not_earned_skipped": round((len(qs) - right - wrong) * mpq, 1),
            "subjects": [{"name": sname(sid), "accuracy": _pct(v["c"], v["w"]), "right": v["c"], "wrong": v["w"], "skipped": v["s"],
                          "time_share": round(100.0 * v["sec"] / total_sec, 1) if total_sec else None, "seconds": v["sec"] if total_sec else None,
                          "net_marks": round(v["c"] * mpq - v["w"] * neg, 1)} for sid, v in sorted(subs.items(), key=lambda kv: sname(kv[0])) if sid != "unknown"],
            "rank": a.get("rank_prediction") if isinstance(a.get("rank_prediction"), dict) else None,
        })
        chap_by_mock.append({cid: _pct(v[0], v[1]) for cid, v in chap.items()})

    # ---- chapter x mock heatmap (chapters answered in 2+ mocks) and first-to-latest movement
    heat_ids = [c for c in {c for m in chap_by_mock for c in m} if sum(1 for m in chap_by_mock if m.get(c) is not None) >= 2]
    sub_of = {}
    for mm in meta.values():
        if mm.get("chapter_id"):
            sub_of[mm["chapter_id"]] = mm.get("subject_id")
    heat_ids.sort(key=lambda c: ((chap_by_mock[-1].get(c) if chap_by_mock[-1].get(c) is not None else 101)))
    heatmap = [{"chapter": cname(c), "subject": sname(sub_of.get(c)), "values": [m.get(c) for m in chap_by_mock]} for c in heat_ids[:14]]
    movement = []
    for c in heat_ids:
        first = next((m[c] for m in chap_by_mock if m.get(c) is not None), None)
        last = next((m[c] for m in reversed(chap_by_mock) if m.get(c) is not None), None)
        if first is not None and last is not None:
            movement.append({"chapter": cname(c), "first": first, "latest": last})
    movement.sort(key=lambda x: x["latest"] - x["first"])

    # ---- one walk over every timed/answered question: subject times (box plot), chapter loss and time, funnel, calendar
    sub_times: Dict[str, List[int]] = defaultdict(list)
    chap_loss: Dict[str, dict] = defaultdict(lambda: {"wrong": 0, "skipped": 0, "att": 0, "c": 0, "sec": 0, "timed": 0})
    guess: Dict[str, List[int]] = defaultdict(lambda: [0, 0])  # quick wrong, wrong
    skipped_long: Dict[str, List[int]] = defaultdict(lambda: [0, 0])  # count, seconds
    per_day: Dict[str, int] = defaultdict(int)
    tot_q = tot_att = tot_right = 0
    buckets = {b[0]: [0, 0, 0] for b in TIME_BUCKETS}
    sub_marks: Dict[str, dict] = defaultdict(lambda: {"net": 0.0, "sec": 0})
    for a in attempts:
        mpq, neg = float(a.get("marks_per_question") or 4), float(a.get("negative_marks") or 0)
        when = a.get("submitted_at")
        day = when.date().isoformat() if when else None
        for q in a.get("questions", []):
            m = meta.get(q.get("question_id"), {})
            sid, cid, st = m.get("subject_id") or "unknown", m.get("chapter_id"), _status(q)
            tot_q += 1
            if day:
                per_day[day] += 1
            if _attempted(q):
                tot_att += 1
            tot_right += st == "correct"
            if cid:
                ch = chap_loss[cid]
                ch["wrong"] += st == "wrong"
                ch["skipped"] += not _attempted(q)
                ch["att"] += _attempted(q)
                ch["c"] += st == "correct"
                if _has_time(q) and _attempted(q):
                    ch["sec"] += q["time_spent_seconds"]
                    ch["timed"] += 1
            if sid != "unknown":
                sub_marks[sid]["net"] += (mpq if st == "correct" else (-neg if st == "wrong" else 0))
            if _has_time(q):
                t_ = q["time_spent_seconds"]
                if sid != "unknown":
                    sub_marks[sid]["sec"] += t_
                if _attempted(q):
                    sub_times[sid].append(t_)
                    for label, lo, hi in TIME_BUCKETS:
                        if lo <= t_ < hi:
                            buckets[label][0] += 1
                            buckets[label][1] += st == "correct"
                            buckets[label][2] += st == "wrong"
                            break
                    if st == "wrong":
                        guess[sid][1] += 1
                        guess[sid][0] += t_ < 15
                elif t_ >= 45:
                    skipped_long[sid][0] += 1
                    skipped_long[sid][1] += t_

    box = []
    for sid, ts in sub_times.items():
        if sid == "unknown" or len(ts) < 5:
            continue
        ts.sort()
        box.append({"subject": sname(sid), "min": ts[0], "q1": round(_quantile(ts, 0.25)), "median": round(_quantile(ts, 0.5)), "q3": round(_quantile(ts, 0.75)), "max": ts[-1], "answers": len(ts)})
    box.sort(key=lambda b: b["subject"])

    chapters_all = []
    for cid, v in chap_loss.items():
        if v["att"] >= 5:
            chapters_all.append({"chapter": cname(cid), "subject": sname(sub_of.get(cid)), "answered": v["att"], "accuracy": _pct(v["c"], v["wrong"]),
                                 "wrong": v["wrong"], "skipped": v["skipped"], "avg_seconds": round(v["sec"] / v["timed"], 1) if v["timed"] else None})
    neg_default = next((float(a.get("negative_marks") or 0) for a in attempts if a.get("negative_marks") is not None), 0.0)
    mpq_default = next((float(a.get("marks_per_question") or 4) for a in attempts if a.get("marks_per_question")), 4.0)
    pareto = sorted(({"chapter": c["chapter"], "subject": c["subject"], "marks_lost": round(c["wrong"] * (mpq_default + neg_default), 1)} for c in chapters_all if c["wrong"]), key=lambda x: -x["marks_lost"])[:8]
    strongest = sorted((c for c in chapters_all if c["accuracy"] is not None), key=lambda c: -c["accuracy"])[:6]
    sinks = sorted((c for c in chapters_all if c["avg_seconds"] is not None), key=lambda c: -c["avg_seconds"])[:8]

    # ---- activity: last 84 days by day, weekday average, weekly table
    today = date.today()
    days84 = [{"date": (today - timedelta(days=i)).isoformat(), "questions": per_day.get((today - timedelta(days=i)).isoformat(), 0)} for i in range(83, -1, -1)]
    wd_totals, wd_days = [0] * 7, [0] * 7
    for iso, n in per_day.items():
        d = date.fromisoformat(iso)
        wd_totals[d.weekday()] += n
        wd_days[d.weekday()] += 1
    weekday = [{"day": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"][i], "average_questions": round(wd_totals[i] / wd_days[i]) if wd_days[i] else 0, "active_days": wd_days[i]} for i in range(7)]
    weeks: Dict[int, dict] = defaultdict(lambda: {"tests": 0, "questions": 0, "c": 0, "w": 0})
    for a in attempts:
        when = a.get("submitted_at")
        if not when:
            continue
        wk = when.date().toordinal() - when.date().weekday()
        weeks[wk]["tests"] += 1
        for q in a.get("questions", []):
            weeks[wk]["questions"] += 1
            weeks[wk]["c"] += _status(q) == "correct"
            weeks[wk]["w"] += _status(q) == "wrong"
    weekly = [{"week_start": date.fromordinal(k).isoformat(), "tests": v["tests"], "questions": v["questions"], "accuracy": _pct(v["c"], v["w"])} for k, v in sorted(weeks.items())[-8:]]

    tried = len({c for c, v in chap_loss.items() if v["att"] > 0})
    last = mocks[-1] if mocks else None
    return {
        "mocks": mocks, "heatmap": heatmap, "movement": movement[:8],
        "time_box": box, "pareto": pareto, "strongest_chapters": strongest, "time_sinks": sinks, "chapters_all": chapters_all[:40],
        "time_buckets": [{"label": l, "answers": v[0], "accuracy": _pct(v[1], v[2]), "wrong": v[2]} for l, v in buckets.items()],
        "guessing_by_subject": [{"subject": sname(s), "quick_wrong": v[0], "wrong": v[1]} for s, v in sorted(guess.items(), key=lambda kv: sname(kv[0])) if s != "unknown"],
        "skipped_after_look": [{"subject": sname(s), "count": v[0], "avg_seconds": round(v[1] / v[0]) if v[0] else 0} for s, v in sorted(skipped_long.items(), key=lambda kv: sname(kv[0])) if s != "unknown"],
        "marks_per_minute": [{"subject": sname(s), "net_marks": round(v["net"], 1), "minutes": round(v["sec"] / 60, 1),
                              "per_minute": round(v["net"] / (v["sec"] / 60), 2) if v["sec"] else None} for s, v in sorted(sub_marks.items(), key=lambda kv: sname(kv[0])) if s != "unknown"],
        "funnel": {"questions": tot_q, "attempted": tot_att, "right": tot_right, "wrong": tot_att - tot_right},
        "calendar_84_days": days84, "weekday": weekday, "weekly": weekly,
        "coverage": {"chapters_tried": tried, "chapters_total": syllabus_chapters, "percent": round(100.0 * tried / syllabus_chapters) if syllabus_chapters else None},
        "latest_mock_waterfall": ({"maximum": last["max_score"], "skipped_not_earned": last["marks_not_earned_skipped"], "wrong_not_earned": last["marks_not_earned_wrong"],
                                   "negative_marks": last["negative_marks"], "score": last["score"]} if last else None),
    }
