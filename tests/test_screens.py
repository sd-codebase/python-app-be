"""Screen layouts live in the database, per app, with every version kept."""
from tests.test_ui_config import admin, client


def get(c):
    return c.get("/api/public/screens/home").json()["data"]


def test_versions_per_app_and_rollback():
    with client("jee-advanced") as one, client("neet") as other:
        head = admin(one)
        default = get(one)
        assert default["screen"] == "home"
        first = one.get("/api/admin/screens/home/versions", headers=head).json()["data"][0]
        assert first["source"] == "default"

        changed = {**default, "state": {"note": 1}}
        saved = one.put("/api/admin/screens/home", json=changed, headers=head)
        assert saved.status_code == 200, saved.text
        assert get(one) == changed
        assert get(other) == default  # the other app is untouched

        back = one.post(f"/api/admin/screens/home/versions/{first['version']}/publish", headers=head)
        assert back.status_code == 200, back.text
        assert get(one) == default
        assert len(one.get("/api/admin/screens/home/versions", headers=head).json()["data"]) == 3

        bad = {**default, "root": {"type": "hologram"}}
        assert one.put("/api/admin/screens/home", json=bad, headers=head).status_code == 422
        away = {**default, "data": {"x": {"source": "api", "path": "https://example.com/x"}}}
        assert one.put("/api/admin/screens/home", json=away, headers=head).status_code == 422
