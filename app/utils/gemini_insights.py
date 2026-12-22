"""Google Gemini call for the performance dashboard's AI insights. Admin-triggered only (admin-ui-api branch).

Only aggregated numbers and topic names go out: no user id, name, phone number or e-mail."""
import json
from typing import Any, Dict, List

import httpx

from app.config import settings

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(Exception):
    pass


def anonymous_summary(d: Dict[str, Any], extras: Dict[str, Any] = None) -> Dict[str, Any]:
    """The part of the computed dashboard that is sent to Gemini. Pure numbers and subject/topic names."""
    def concept(c):
        return {"concept": c.get("name"), "chapter": c.get("chapter"), "subject": c.get("subject"), "attempted": c.get("attempted"), "accuracy_percent": c.get("accuracy")}

    x = extras or {}
    return {
        "activity": x.get("activity"),
        "mock_summary": x.get("mock_summary"),
        "time_by_answer_duration": x.get("time_buckets"),
        "guessing": x.get("guessing"),
        "improving_concepts": [{"concept": c["name"], "earlier_percent": c["earlier"], "recent_percent": c["recent"]} for c in x.get("improving_concepts", [])],
        "declining_concepts": [{"concept": c["name"], "earlier_percent": c["earlier"], "recent_percent": c["recent"]} for c in x.get("declining_concepts", [])],
        "overall": d.get("overall"),
        "time_habits": d.get("time"),
        "subjects": [{k: s.get(k) for k in ("name", "attempted", "correct", "wrong", "accuracy", "avg_seconds")} for s in d.get("subjects", [])],
        "weakest_concepts": [concept(c) for c in d.get("weakest_concepts", [])[:8]],
        "strongest_concepts": [concept(c) for c in d.get("strongest_concepts", [])[:5]],
        "accuracy_by_difficulty_level": d.get("difficulty"),
        "mock_scores_percent": [m.get("percentage") for m in d.get("mock_trend", [])],
    }


def build_prompt(summary: Dict[str, Any], language: str) -> str:
    return (
        "You are a friendly exam coach for an Indian competitive-exam student. Below are anonymous statistics from their practice tests.\n"
        f"Write in {language}. Keep exam terms (mock test, PYQ, negative marking) in English.\n"
        "Give: a one-sentence summary of where they stand, and 4 to 5 short, specific, actionable tips. "
        "Name the concepts to revise (use the concept names given, do not invent any), say how to use time, and how to cut negative marks. "
        "Be encouraging, never harsh. Do not mention these statistics as 'JSON' or 'data'. No medical or personal advice.\n"
        'Answer ONLY as JSON: {"summary": "...", "tips": ["...", "..."]}\n\n'
        f"Statistics:\n{json.dumps(summary, ensure_ascii=False)}"
    )


def parse_reply(body: Dict[str, Any]) -> Dict[str, Any]:
    try:
        text = body["candidates"][0]["content"]["parts"][0]["text"]
        out = json.loads(text)
        summary = str(out.get("summary", "")).strip()
        tips: List[str] = [str(t).strip() for t in out.get("tips", []) if str(t).strip()]
    except (KeyError, IndexError, ValueError, TypeError, AttributeError) as e:
        raise GeminiError(f"Unreadable reply from Gemini: {e}")
    if not tips:
        raise GeminiError("Gemini returned no tips")
    return {"summary": summary[:400], "tips": [t[:400] for t in tips[:6]]}


async def generate(summary: Dict[str, Any], language: str = "English") -> Dict[str, Any]:
    if not settings.gemini_api_key:
        raise GeminiError("GEMINI_API_KEY is not set in be/.env")
    payload = {
        "contents": [{"parts": [{"text": build_prompt(summary, language)}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
    }
    async with httpx.AsyncClient(timeout=60) as c:
        r = await c.post(API.format(model=settings.gemini_model), json=payload, headers={"x-goog-api-key": settings.gemini_api_key})
    if r.status_code == 429:
        raise GeminiError("Gemini free limit reached (429). Try again later.")
    if r.status_code != 200:
        raise GeminiError(f"Gemini answered {r.status_code}")
    return parse_reply(r.json())
