"""Feature flag rules (pure functions, no database).

A flag document (collection `feature_flags`, one per key, in each app's own database):
  key, enabled, platforms [], min_app_version, max_app_version,
  allow_users [], deny_users [], rollout_percent (0-100), rules [], updated_by, updated_at.
`rules` (2027-01-02): a list of {platforms [android|ios|web], users [user ids], min_app_version, max_app_version}, every
part optional. Inside one rule every filled part must hold; a blank part matches anything; a rule with no part at all
is ignored. The flag is on for a request when any rule matches, even while the master switch (`enabled`) is off, e.g.
{platforms: [android], users: [demo id], min_app_version: 1.4.2} = only the demo, only on Android, from 1.4.2.
Unlike the old allow list (any platform, any version, kept as it was), a rule's platform and version parts are checked.
Typed settings use the same collection: {key, type: int|float|string|json, value, overrides: [{value,
users, platforms, min_app_version, max_app_version}]}; the first matching override wins.

Old documents hold only {key, enabled}; every other field is optional, so they keep working.
Order of the rules: deny list, allow list, rules, master switch, platform, version range, rollout percent.
"""
import hashlib
import re
from typing import Any, Dict, Optional, Tuple

PLATFORMS = ("android", "ios", "web")


def parse_version(value: Optional[str]) -> Optional[Tuple[int, ...]]:
    """'1.3.2' -> (1, 3, 2). Anything without a leading number returns None (unknown version)."""
    if not value:
        return None
    parts = []
    for piece in str(value).strip().lstrip("vV").split("."):
        match = re.match(r"\d+", piece)
        if not match:
            break
        parts.append(int(match.group()))
    return tuple(parts) if parts else None


def _pad(a: Tuple[int, ...], b: Tuple[int, ...]):
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)), b + (0,) * (n - len(b))


def version_in_range(version: Optional[str], low: Optional[str], high: Optional[str]) -> bool:
    """True when `version` is within [low, high]. A missing bound is open. An unknown version fails a bound."""
    lo, hi = parse_version(low), parse_version(high)
    if lo is None and hi is None:
        return True
    current = parse_version(version)
    if current is None:
        return False
    if lo is not None:
        a, b = _pad(current, lo)
        if a < b:
            return False
    if hi is not None:
        a, b = _pad(current, hi)
        if a > b:
            return False
    return True


def rollout_bucket(key: str, user_id: str) -> int:
    """A stable number 0-99 for this user and flag (the same user always lands in the same bucket)."""
    digest = hashlib.sha256(f"{key}:{user_id}".encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % 100


def is_flag_on(flag: Dict[str, Any], user_id: Optional[str], version: Optional[str], platform: Optional[str]) -> bool:
    uid = str(user_id) if user_id else ""
    if uid and uid in (flag.get("deny_users") or []):
        return False
    if uid and uid in (flag.get("allow_users") or []):
        return True
    if any(rule_matches(r, uid, version, platform) for r in (flag.get("rules") or []) if isinstance(r, dict)):
        return True
    if not flag.get("enabled"):
        return False
    platforms = [p.lower() for p in (flag.get("platforms") or [])]
    if platforms and (platform or "").lower() not in platforms:
        return False
    if not version_in_range(version, flag.get("min_app_version"), flag.get("max_app_version")):
        return False
    percent = flag.get("rollout_percent")
    if percent is not None and percent < 100:
        if not uid:
            return False
        return rollout_bucket(str(flag.get("key", "")), uid) < max(int(percent), 0)
    return True


RULE_PARTS = ("platforms", "users", "min_app_version", "max_app_version")


def rule_matches(rule: Dict[str, Any], user_id: Optional[str], version: Optional[str], platform: Optional[str]) -> bool:
    """A switch rule: every part it fills must hold. An empty rule matches nobody (the master switch is for everyone)."""
    if not any(rule.get(k) for k in RULE_PARTS):
        return False
    return override_matches(rule, user_id, version, platform)


VALUE_TYPES = ("int", "float", "string", "json")


def is_value_setting(doc: Dict[str, Any]) -> bool:
    return (doc.get("type") or "bool") in VALUE_TYPES


def coerce_value(type_: str, value: Any) -> Any:
    """Check a setting value against its type. Raises ValueError when it does not fit."""
    if type_ == "int":
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("Value must be a whole number")
        return value
    if type_ == "float":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("Value must be a number")
        return float(value)
    if type_ == "string":
        if not isinstance(value, str):
            raise ValueError("Value must be text")
        return value
    if type_ == "json":
        if not isinstance(value, (dict, list)):
            raise ValueError("Value must be a JSON object or list")
        return value
    raise ValueError(f"Unknown type {type_}")


def override_matches(rule: Dict[str, Any], user_id: Optional[str], version: Optional[str], platform: Optional[str]) -> bool:
    """An override applies when every condition it names holds (users, platforms, version range)."""
    users = rule.get("users") or []
    if users and (not user_id or str(user_id) not in users):
        return False
    platforms = [p.lower() for p in (rule.get("platforms") or [])]
    if platforms and (platform or "").lower() not in platforms:
        return False
    return version_in_range(version, rule.get("min_app_version"), rule.get("max_app_version"))


def resolve_value(setting: Dict[str, Any], user_id: Optional[str], version: Optional[str], platform: Optional[str]) -> Any:
    """The value this user, version and platform gets: the first matching override, else the default."""
    for rule in setting.get("overrides") or []:
        if override_matches(rule, user_id, version, platform):
            return rule.get("value")
    return setting.get("value")


SERVER_ONLY_PREFIX = "server_"


def server_only(doc: Dict[str, Any]) -> bool:
    """Settings named server_* (API keys and the like) are read by the backend only, never sent to the apps."""
    return str(doc.get("key", "")).startswith(SERVER_ONLY_PREFIX)


def evaluate_all(flags, user_id: Optional[str], version: Optional[str], platform: Optional[str]) -> Dict[str, bool]:
    """{key: on/off} for every on/off flag. The app gets only this, never the rules."""
    return {f["key"]: is_flag_on(f, user_id, version, platform) for f in flags if f.get("key") and not is_value_setting(f) and not server_only(f)}


def evaluate_values(settings, user_id: Optional[str], version: Optional[str], platform: Optional[str]) -> Dict[str, Any]:
    """{key: value} for every typed setting (number, text or JSON)."""
    return {d["key"]: resolve_value(d, user_id, version, platform) for d in settings if d.get("key") and is_value_setting(d) and not server_only(d)}
