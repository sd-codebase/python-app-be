from app.utils.app_version import update_status, version_lt


def test_version_lt_compares_numbers():
    assert version_lt("1.3.1", "1.4.0") and version_lt("1.9.0", "1.10.0") and version_lt("1.3", "1.3.1")
    assert not version_lt("1.4.0", "1.4.0") and not version_lt("2.0.0", "1.9.9")


def test_unknown_or_missing_versions_are_never_older():
    for a, b in [(None, "1.0"), ("1.0", None), ("abc", "1.0"), ("1.0", ""), ("", "")]:
        assert version_lt(a, b) is False


def test_update_status():
    assert update_status("1.3.1", "1.4.0", "1.3.0") == {"update_available": True, "force_update": False}
    assert update_status("1.2.0", "1.4.0", "1.3.0") == {"update_available": True, "force_update": True}
    assert update_status("1.4.0", "1.4.0", "1.3.0") == {"update_available": False, "force_update": False}
    assert update_status("1.3.1", None, None) == {"update_available": False, "force_update": False}


def test_gate_never_blocks_the_web_app():
    import asyncio
    from starlette.requests import Request
    from app.routes import app_version as av

    async def boom(*a, **k):
        raise AssertionError("web must not be checked")
    av.minimum_for, old = boom, av.minimum_for
    try:
        scope = {"type": "http", "method": "GET", "path": "/api/tests", "headers": [(b"x-app-version", b"0.0.1"), (b"x-app-platform", b"web")], "query_string": b""}
        async def nxt(req):
            return "passed"
        assert asyncio.run(av.version_gate(Request(scope), nxt)) == "passed"
    finally:
        av.minimum_for = old
