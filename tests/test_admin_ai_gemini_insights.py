import json

import pytest

from app.admin.ai.gemini_insights import GeminiError, anonymous_summary, build_prompt, parse_reply


def reply(obj):
    return {"candidates": [{"content": {"parts": [{"text": json.dumps(obj)}]}}]}


def test_parse_reply_ok_and_trims():
    out = parse_reply(reply({"summary": " You are doing well. ", "tips": ["Revise Newton laws", "", "Skip when unsure"]}))
    assert out == {"summary": "You are doing well.", "tips": ["Revise Newton laws", "Skip when unsure"]}


@pytest.mark.parametrize("body", [{}, {"candidates": []}, reply({"summary": "x", "tips": []}), {"candidates": [{"content": {"parts": [{"text": "not json"}]}}]}])
def test_parse_reply_bad(body):
    with pytest.raises(GeminiError):
        parse_reply(body)


def test_summary_and_prompt_carry_no_identity():
    numbers = {"overall": {"tests": 3}, "subjects": [{"name": "Physics", "attempted": 10, "correct": 5, "wrong": 5, "accuracy": 50, "avg_seconds": 40, "user_id": "u1"}],
               "weakest_concepts": [{"name": "Newton laws", "chapter": "Motion", "subject": "Physics", "attempted": 6, "accuracy": 20}], "user_id": "u1", "full_name": "Asha"}
    text = build_prompt(anonymous_summary(numbers, {"time_buckets": []}), "Marathi")
    assert "Newton laws" in text and "Marathi" in text
    assert "u1" not in text and "Asha" not in text


def test_usable_models_keeps_generate_content_only():
    from app.admin.ai.gemini_insights import usable_models
    body = {"models": [
        {"name": "models/embedding-001", "supportedGenerationMethods": ["embedContent"]},
        {"name": "models/gemini-2.5-flash", "supportedGenerationMethods": ["generateContent", "countTokens"]},
        {"name": "models/imagen-x", "supportedGenerationMethods": ["generateContent"]},
    ]}
    assert usable_models(body) == ["gemini-2.5-flash", "imagen-x"]
