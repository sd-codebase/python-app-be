from app.routes import share
from app.routes.share import link_text, message_key, pick_message, share_link, stored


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


def test_stored_links_are_none_when_unset_or_blank():
    config = {"android_url": " https://x/android ", "ios_url": "  "}
    assert stored(config, "android_url") == "https://x/android"
    assert stored(config, "ios_url") is None
    assert stored(None, "android_url") is None


def test_share_link_is_the_apps_get_page(monkeypatch):
    for database, app in (("jee-mains", "jeemain"), ("neet", "neet"), ("jee-advanced", "jeeadvanced"),
                          ("mpsc-gs", "mpscgs"), ("mht-cet-pcm", "mhtcetpcm"), ("mht-cet-pcb", "mhtcetpcb"),
                          ("police-bharti", "policebharti")):
        monkeypatch.setattr(share.settings, "database_name", database)
        assert share_link() == f"https://entrancemocktest.in/get/{app}"


def test_words_before_the_link(monkeypatch):
    monkeypatch.setattr(share.settings, "database_name", "neet")
    assert link_text(None) == "Install the app now:"
    assert link_text({"link_text": "Try it:"}) == "Try it:"
    monkeypatch.setattr(share.settings, "database_name", "mpsc-gs")
    assert link_text({}).endswith("install करा:")
