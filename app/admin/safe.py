"""What may leave the admin app: secrets never, phone numbers masked unless asked for."""
import re
from datetime import datetime

from bson import ObjectId

SECRET_KEY = re.compile(r"password|passwd|otp|token|secret|authorization", re.I)
PHONE = re.compile(r"(?<!\d)((?:91)?[6-9]\d)\d{5}(\d{3})(?!\d)")


def mask_phones(text: str) -> str:
    return PHONE.sub(r"\1•••••\2", text)


def clean(value, show_phones: bool = False):
    """A JSON-ready copy of a database value without secret fields."""
    if isinstance(value, dict):
        return {k: clean(v, show_phones) for k, v in value.items() if not SECRET_KEY.search(str(k))}
    if isinstance(value, (list, tuple)):
        return [clean(v, show_phones) for v in value]
    if isinstance(value, datetime):
        return value.isoformat() + "Z"
    if isinstance(value, (ObjectId, bytes)):
        return str(value)
    if isinstance(value, str) and not show_phones:
        return mask_phones(value)
    return value
