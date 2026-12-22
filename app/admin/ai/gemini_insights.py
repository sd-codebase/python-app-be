"""Google Gemini call for the performance dashboard's AI insights. Admin-triggered only (admin-ui-api branch).
The API key and model live in the database (collection app_secrets, doc {_id: "gemini"}), set from the admin dashboard; never in env or code.

Only aggregated numbers and topic names go out: no user id, name, phone number or e-mail."""
import json
from typing import Any, Dict, List

import httpx

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(Exception):
    pass


def anonymous_summary(d: Dict[str, Any], extras: Dict[str, Any] = None, course: str = "") -> Dict[str, Any]:
    """The part of the computed dashboard that is sent to Gemini. Pure numbers and subject/topic names."""
    def concept(c):
        return {"concept": c.get("name"), "chapter": c.get("chapter"), "subject": c.get("subject"), "attempted": c.get("attempted"), "accuracy_percent": c.get("accuracy")}

    x = extras or {}
    tests = [
        {"type": t.get("type"), "name": t.get("name"), "date": (t.get("date") or "")[:10], "accuracy_percent": t.get("accuracy"),
         "attempted_percent": t.get("attempt_rate"), "score_percent": t.get("percentage")}
        for t in x.get("test_trend", [])
    ]
    return {
        "course": course or None,
        "recent_tests_oldest_first": tests,
        "chapters_weakest_first": [{"chapter": c["name"], "subject": c["subject"], "answered": c["attempted"], "accuracy_percent": c["accuracy"], "avg_seconds": c["avg_seconds"]} for c in x.get("chapters", [])[:12]],
        "subjects_by_difficulty": [{"subject": s["name"], "skipped_percent": s["skip_rate"], "by_difficulty": s["by_difficulty"]} for s in x.get("subjects_detail", [])],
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
        "Use the course, the test list, time spent and difficulty to be specific. Name the concepts to revise (use the concept names given, do not invent any), say how to use time, and how to cut negative marks. "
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


async def generate(summary: Dict[str, Any], language: str, api_key: str, model: str) -> Dict[str, Any]:
    if not api_key:
        raise GeminiError("The Gemini API key is not set. Save it in the admin dashboard first.")
    payload = {
        "contents": [{"parts": [{"text": build_prompt(summary, language)}]}],
        "generationConfig": {"temperature": 0.4, "responseMimeType": "application/json"},
    }
    try:
        async with httpx.AsyncClient(timeout=90) as c:
            r = await c.post(API.format(model=model), json=payload, headers={"x-goog-api-key": api_key})
    except httpx.TimeoutException:
        raise GeminiError(f"Gemini did not answer in time with {model}. Try again or pick a lighter model.")
    if r.status_code == 429:
        raise GeminiError("Gemini free limit reached (429). Try again later.")
    if r.status_code != 200:
        raise GeminiError(f"Gemini answered {r.status_code}: {_error_text(r)}")
    return parse_reply(r.json())


def _error_text(r) -> str:
    """Google's own reason (for example 'model not found' or 'API key not valid'); it never contains our key."""
    try:
        return str(r.json().get("error", {}).get("message", ""))[:400]
    except ValueError:
        return ""


def usable_models(body: Dict[str, Any]) -> List[str]:
    """Names (without the 'models/' prefix) of the models this key can call with generateContent, text models first."""
    names = [m["name"].split("/", 1)[-1] for m in body.get("models", []) if "generateContent" in m.get("supportedGenerationMethods", []) and m.get("name")]
    return sorted(set(names), key=lambda n: (not n.startswith("gemini"), n))


async def list_models(api_key: str) -> List[str]:
    if not api_key:
        raise GeminiError("The Gemini API key is not set. Save it in the admin dashboard first.")
    async with httpx.AsyncClient(timeout=30) as c:
        r = await c.get("https://generativelanguage.googleapis.com/v1beta/models", params={"pageSize": 200}, headers={"x-goog-api-key": api_key})
    if r.status_code != 200:
        raise GeminiError(f"Gemini answered {r.status_code}: {_error_text(r)}")
    return usable_models(r.json())
