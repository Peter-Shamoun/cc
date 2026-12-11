from __future__ import annotations

import time

REASONS: list[dict] = [
    {"id": "correct", "label": "Correct", "rating": "up"},
    {"id": "clear", "label": "Easy to understand", "rating": "up"},
    {"id": "fast", "label": "Fast", "rating": "up"},
    {"id": "wrong_numbers", "label": "Numbers look wrong", "rating": "down"},
    {"id": "wrong_query", "label": "Wrong filters or SQL", "rating": "down"},
    {"id": "misunderstood", "label": "Misunderstood the question", "rating": "down"},
    {"id": "missing_data", "label": "Missing data", "rating": "down"},
    {"id": "too_slow", "label": "Too slow", "rating": "down"},
    {"id": "other", "label": "Something else", "rating": "down"},
]
_RATING = {r["id"]: r["rating"] for r in REASONS}
MAX_COMMENT = 1000


def check(rating: str, reasons: list[str]) -> str | None:
    for reason in reasons:
        if reason not in _RATING:
            return "Unknown feedback reason."
        if _RATING[reason] != rating:
            return "That reason doesn't match the rating."
    return None


def record(rating: str, reasons: list[str], comment: str | None) -> dict:
    out = {"rating": rating, "reasons": list(dict.fromkeys(reasons)),
           "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    if comment and comment.strip():
        out["comment"] = comment.strip()
    return out


def apply(conv: dict, message_id: str, feedback: dict | None) -> str:
    for message in conv["messages"]:
        if message.get("id") == message_id:
            if message.get("role") != "assistant":
                return "not_assistant"
            if feedback is None:
                message.pop("feedback", None)
            else:
                message["feedback"] = feedback
            return "ok"
    return "missing"
