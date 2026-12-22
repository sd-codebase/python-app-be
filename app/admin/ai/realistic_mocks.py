"""Which full mocks count as a real attempt, for choosing students whose AI insights are worth generating (admin-ui-api branch).

A mock is realistic when it looks like the student really sat it, not a few questions left open for hours:
 - taken with a build that tracks time per question
 - at least 50% of the questions answered
 - total time between 30% of the time limit and the limit (a small slack allowed)
 - at least 15 seconds per answered question on average
 - no single question over 15 minutes
 - not flagged by the server's time check (`time_suspect`)"""
from typing import Any, Dict, List

MIN_ATTEMPTED_SHARE = 0.5
MIN_TIME_SHARE = 0.3
MAX_TIME_SLACK_SECONDS = 90
MIN_AVG_SECONDS_PER_ANSWER = 15
MAX_SINGLE_QUESTION_SECONDS = 900


def is_realistic_mock(a: Dict[str, Any]) -> bool:
    """`a` needs: total_questions, attempted, timed (questions with a recorded time), max_question_seconds, time_limit_minutes, time_taken_seconds."""
    total = a.get("total_questions") or 0
    attempted = a.get("attempted") or 0
    limit = (a.get("time_limit_minutes") or 0) * 60
    taken = a.get("time_taken_seconds") or 0
    if a.get("time_suspect") or not total or not limit or not a.get("timed"):
        return False
    if attempted < MIN_ATTEMPTED_SHARE * total:
        return False
    if taken < MIN_TIME_SHARE * limit or taken > limit + MAX_TIME_SLACK_SECONDS:
        return False
    if taken / max(attempted, 1) < MIN_AVG_SECONDS_PER_ANSWER:
        return False
    if (a.get("max_question_seconds") or 0) > MAX_SINGLE_QUESTION_SECONDS:
        return False
    return True


def mock_pipeline(user_ids: List[str] = None, limit: int = 4000) -> List[dict]:
    """Mongo pipeline: one row per full-mock attempt with only the numbers the rule needs (no question text)."""
    match: Dict[str, Any] = {"test_type": "course"}
    if user_ids is not None:
        match["user_id"] = {"$in": user_ids}
    answered = {"$not": [{"$in": [{"$ifNull": ["$$q.user_answer", None]}, [None, ""]]}]}
    return [
        {"$match": match},
        {"$sort": {"submitted_at": -1}},
        {"$limit": limit},
        {"$project": {
            "_id": 0, "user_id": 1, "submitted_at": 1, "time_limit_minutes": 1, "time_taken_seconds": 1, "total_questions": 1, "time_suspect": 1,
            "attempted": {"$size": {"$filter": {"input": {"$ifNull": ["$questions", []]}, "as": "q", "cond": answered}}},
            "timed": {"$size": {"$filter": {"input": {"$ifNull": ["$questions", []]}, "as": "q", "cond": {"$isNumber": "$$q.time_spent_seconds"}}}},
            "max_question_seconds": {"$max": "$questions.time_spent_seconds"},
        }},
    ]
