"""JSON encoding for documents stored in JSONB.

JSON has no datetime type, so datetimes are stored as marked strings. The marker keeps them
distinct from ordinary strings, and the fixed width keeps them sortable.
"""
import json
from datetime import datetime, timezone

_MARK = "\u0001D"
_ESCAPED_MARK = "\\u0001D"


def encode_datetime(value: datetime) -> str:
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    # Mongo stores milliseconds; match it so old and new responses are identical
    value = value.replace(microsecond=value.microsecond // 1000 * 1000)
    return _MARK + value.isoformat(timespec="microseconds")


def prepare(value):
    """Make a value JSON serialisable."""
    if isinstance(value, datetime):
        return encode_datetime(value)
    if isinstance(value, dict):
        return {k: prepare(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [prepare(v) for v in value]
    return value


def revive(value):
    if isinstance(value, str):
        return datetime.fromisoformat(value[2:]) if value.startswith(_MARK) else value
    if isinstance(value, dict):
        return {k: revive(v) for k, v in value.items()}
    if isinstance(value, list):
        return [revive(v) for v in value]
    return value


def dumps(value) -> str:
    return json.dumps(prepare(value), ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def loads(text: str):
    data = json.loads(text)
    return revive(data) if _ESCAPED_MARK in text else data
