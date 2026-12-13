from app.routes.share import message_key, pick_link, pick_message


def test_full_mock_uses_the_course_id():
    assert message_key("test", {"test_type": "course", "reference_id": "c1"}) == ("full_mock", "c1")


def test_topic_chapter_subject_keep_their_type():
    for t in ("topic", "chapter", "subject"):
        assert message_key("test", {"test_type": t, "reference_id": "r"}) == (t, "r")


def test_paper_and_daily_set_keys():
    assert message_key("pyq", {"paper_slug": "neet-2024"}) == ("pyq", "neet-2024")
    assert message_key("dpp", {"key": "0308", "subject_key": "Chemistry"}) == ("dpp", "0308:Chemistry")


def test_attempt_without_a_key():
    assert message_key("test", {"test_type": "", "reference_id": ""}) is None
    assert message_key("dpp", {"subject_key": "Chemistry"}) is None


def test_picks_only_active_texts():
    doc = {"messages": [{"text": "off", "active": False}, {"text": "on", "active": True}]}
    assert {pick_message(doc) for _ in range(20)} == {"on"}


def test_nothing_to_pick():
    assert pick_message(None) is None
    assert pick_message({"messages": [{"text": "off", "active": False}]}) is None


def test_link_per_platform_with_web_as_fallback():
    config = {"android_url": "a", "ios_url": "", "web_url": "w"}
    assert pick_link(config, "android") == "a"
    assert pick_link(config, "ios") == "w"
    assert pick_link(config, "web") == "w"
    assert pick_link(None, "android") is None
