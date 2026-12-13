from app.routes.features import visible_links


def test_nothing_is_shown_while_the_flag_is_off():
    links = {"youtube": "https://youtube.com/@x"}
    assert visible_links({}, links) == []
    assert visible_links({"social_links": False}, links) == []


def test_only_platforms_with_a_link_in_a_fixed_order():
    links = {"telegram": "https://t.me/x", "instagram": " https://instagram.com/x ", "youtube": ""}
    shown = visible_links({"social_links": True}, links)
    assert [i["platform"] for i in shown] == ["instagram", "telegram"]
    assert shown[0]["url"] == "https://instagram.com/x"


def test_links_that_are_not_https_or_not_known_are_left_out():
    links = {"x": "http://x.com/a", "facebook": "javascript:alert(1)", "whatsapp": None, "myspace": "https://m.com"}
    assert visible_links({"social_links": True}, links) == []
