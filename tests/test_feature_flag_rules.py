from app.utils.feature_flags import evaluate_all, is_flag_on, parse_version, rollout_bucket, version_in_range


def flag(**kw):
    return {"key": "credits", "enabled": True, **kw}


def test_old_document_with_only_enabled_still_works():
    assert is_flag_on({"key": "social_links", "enabled": True}, "u1", None, None) is True
    assert is_flag_on({"key": "social_links", "enabled": False}, "u1", "1.3.2", "android") is False


def test_missing_enabled_is_off():
    assert is_flag_on({"key": "x"}, "u1", "1.0.0", "ios") is False


def test_parse_version():
    assert parse_version("1.3.2") == (1, 3, 2)
    assert parse_version("v1.4") == (1, 4)
    assert parse_version("1.3.2-beta") == (1, 3, 2)
    assert parse_version("") is None and parse_version("abc") is None and parse_version(None) is None


def test_version_range_compares_numbers_not_text():
    assert version_in_range("1.10.0", "1.9.0", None) is True
    assert version_in_range("1.3", "1.3.0", "1.3.0") is True
    assert version_in_range("1.3.1", None, "1.3.0") is False
    assert version_in_range("1.2.9", "1.3.0", None) is False
    assert version_in_range(None, "1.3.0", None) is False  # unknown version fails a bound
    assert version_in_range(None, None, None) is True


def test_platform_filter():
    f = flag(platforms=["android"])
    assert is_flag_on(f, "u", "1.0.0", "android") is True
    assert is_flag_on(f, "u", "1.0.0", "ios") is False
    assert is_flag_on(f, "u", "1.0.0", None) is False


def test_version_filter_keeps_old_apps_off():
    f = flag(min_app_version="1.4.0")
    assert is_flag_on(f, "u", "1.3.2", "android") is False
    assert is_flag_on(f, "u", "1.4.0", "android") is True


def test_allow_user_overrides_everything_but_deny_beats_allow():
    f = flag(enabled=False, min_app_version="9.0.0", allow_users=["u1"], deny_users=["u2"])
    assert is_flag_on(f, "u1", "1.0.0", "ios") is True
    assert is_flag_on(f, "u3", "1.0.0", "ios") is False
    both = flag(allow_users=["u1"], deny_users=["u1"])
    assert is_flag_on(both, "u1", "1.0.0", "ios") is False


def test_rollout_is_stable_and_roughly_proportional():
    assert rollout_bucket("credits", "u1") == rollout_bucket("credits", "u1")
    f = flag(rollout_percent=30)
    on = sum(is_flag_on(f, f"user{i}", "1.0.0", "ios") for i in range(2000))
    assert 450 < on < 750
    assert is_flag_on(flag(rollout_percent=0), "u1", "1.0.0", "ios") is False
    assert is_flag_on(flag(rollout_percent=100), "u1", "1.0.0", "ios") is True


def test_rollout_without_user_is_off():
    assert is_flag_on(flag(rollout_percent=50), None, "1.0.0", "ios") is False


def test_a_wider_rollout_keeps_users_already_on():
    small, big = flag(rollout_percent=10), flag(rollout_percent=50)
    for i in range(500):
        if is_flag_on(small, f"u{i}", "1", "ios"):
            assert is_flag_on(big, f"u{i}", "1", "ios")


def test_evaluate_all_returns_only_booleans():
    out = evaluate_all([flag(), {"key": "b", "enabled": False}, {"enabled": True}], "u1", "1.0.0", "ios")
    assert out == {"credits": True, "b": False}


# ---- typed settings ----
import pytest

from app.utils.feature_flags import coerce_value, evaluate_values, resolve_value


def setting(**kw):
    return {"key": "cost_chapter_generate", "type": "int", "value": 3, **kw}


def test_default_value_without_overrides():
    assert resolve_value(setting(), "u1", "1.0.0", "ios") == 3


def test_first_matching_override_wins():
    s = setting(overrides=[
        {"value": 1, "users": ["u1"]},
        {"value": 5, "platforms": ["android"], "min_app_version": "1.4.0"},
    ])
    assert resolve_value(s, "u1", "1.0.0", "ios") == 1
    assert resolve_value(s, "u2", "1.4.1", "android") == 5
    assert resolve_value(s, "u2", "1.3.0", "android") == 3
    assert resolve_value(s, "u2", "1.4.1", "ios") == 3


def test_override_with_users_needs_a_user():
    s = setting(overrides=[{"value": 9, "users": ["u1"]}])
    assert resolve_value(s, None, "1", "ios") == 3


def test_typed_values_and_flags_are_kept_apart():
    docs = [setting(), {"key": "credits", "enabled": True}, {"key": "x", "type": "bool", "enabled": False}]
    assert evaluate_values(docs, "u", "1", "ios") == {"cost_chapter_generate": 3}
    assert evaluate_all(docs, "u", "1", "ios") == {"credits": True, "x": False}


def test_coerce_value():
    assert coerce_value("int", 5) == 5
    assert coerce_value("float", 5) == 5.0
    assert coerce_value("string", "a") == "a"
    assert coerce_value("json", {"a": 1}) == {"a": 1}
    for t, v in [("int", True), ("int", 1.5), ("int", "5"), ("string", 5), ("float", "x"), ("json", "text"), ("other", 1)]:
        with pytest.raises(ValueError):
            coerce_value(t, v)


# --- switch rules (2027-01-02): platform + users + version, all optional ---
from app.utils.feature_flags import rule_matches

DEMO = "demo-id"


def _rules(*rules, **kw):
    return {"key": "payments", "enabled": False, "rules": list(rules), **kw}


def test_rule_android_demo_from_version():
    f = _rules({"platforms": ["android"], "users": [DEMO], "min_app_version": "1.4.2"})
    assert is_flag_on(f, DEMO, "1.4.2", "android")
    assert is_flag_on(f, DEMO, "1.5.0", "android")
    assert not is_flag_on(f, DEMO, "1.4.1", "android")      # too old
    assert not is_flag_on(f, DEMO, "1.4.2", "ios")          # other platform
    assert not is_flag_on(f, DEMO, "1.4.2", "web")
    assert not is_flag_on(f, DEMO, "1.4.2", None)           # no platform header: safe side
    assert not is_flag_on(f, DEMO, None, "android")         # unknown version fails a bound
    assert not is_flag_on(f, "someone", "1.4.2", "android")
    assert not is_flag_on(f, None, "1.4.2", "android")


def test_rule_parts_are_optional():
    assert is_flag_on(_rules({"platforms": ["web"]}), "anyone", None, "web")
    assert not is_flag_on(_rules({"platforms": ["web"]}), "anyone", None, "android")
    assert is_flag_on(_rules({"users": [DEMO]}), DEMO, None, None)           # users only = any platform, any version
    assert is_flag_on(_rules({"max_app_version": "1.4.1"}), None, "1.4.0", "ios")
    assert not is_flag_on(_rules({"max_app_version": "1.4.1"}), None, "1.4.2", "ios")


def test_empty_rule_matches_nobody():
    assert not rule_matches({}, DEMO, "1.0.0", "android")
    assert not is_flag_on(_rules({}, {"platforms": []}), DEMO, "1.0.0", "android")


def test_any_rule_is_enough_and_deny_still_wins():
    f = _rules({"platforms": ["android"], "users": [DEMO]}, {"platforms": ["ios"], "users": [DEMO, "owner"]}, deny_users=["owner"])
    assert is_flag_on(f, DEMO, "1.0", "android") and is_flag_on(f, DEMO, "1.0", "ios")
    assert not is_flag_on(f, "owner", "1.0", "ios")         # deny list beats rules


def test_old_allow_list_keeps_meaning_any_platform():
    f = {"key": "payments", "enabled": False, "allow_users": [DEMO], "platforms": ["android"]}
    assert is_flag_on(f, DEMO, None, "ios")


def test_master_on_ignores_rules_for_others():
    f = _rules({"platforms": ["android"], "users": [DEMO]}, enabled=True)
    assert is_flag_on(f, "someone", "1.0", "ios")


def test_bad_rule_entries_are_skipped():
    f = {"key": "payments", "enabled": False, "rules": ["junk", None, {"users": [DEMO]}]}
    assert is_flag_on(f, DEMO, None, None)
