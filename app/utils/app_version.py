"""Version checks for the update dialog and the forced update (pure functions)."""
from typing import Any, Dict, Optional

from app.utils.feature_flags import _pad, parse_version


def version_lt(a: Optional[str], b: Optional[str]) -> bool:
    """True when version a is older than version b. An unknown or empty side is never older."""
    pa, pb = parse_version(a), parse_version(b)
    if pa is None or pb is None:
        return False
    x, y = _pad(pa, pb)
    return x < y


def update_status(version: Optional[str], latest: Optional[str], min_supported: Optional[str]) -> Dict[str, Any]:
    """update_available: a newer build exists (the app may offer Skip). force_update: below the minimum (no Skip)."""
    return {
        "update_available": version_lt(version, latest),
        "force_update": version_lt(version, min_supported),
    }
