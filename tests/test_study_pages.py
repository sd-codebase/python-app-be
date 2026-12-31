import asyncio

from app.utils import study_pages


class _Cursor:
    def __init__(self, rows):
        self.rows = rows

    def sort(self, key, direction):
        self.rows = sorted(self.rows, key=lambda r: r.get(key, 0) * direction)
        return self

    def __aiter__(self):
        self._it = iter(self.rows)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration:
            raise StopAsyncIteration


class _Coll:
    def __init__(self, rows):
        self.rows = rows

    def find(self, query, projection=None):
        ids = set(query["chapter_id"]["$in"])
        rows = [r for r in self.rows if r["chapter_id"] in ids and r.get("is_active") is True and r.get("checked") is True]
        return _Cursor(rows)


class _DB:
    def __init__(self, rows):
        self.study_pages = _Coll(rows)


ROWS = [
    {"id": "p1", "chapter_id": "c1", "version": 1, "is_active": True, "checked": True},
    {"id": "p1b", "chapter_id": "c1", "version": 2, "is_active": True, "checked": True},
    {"id": "p2", "chapter_id": "c2", "version": 1, "is_active": False, "checked": True},
    {"id": "p3", "chapter_id": "c3", "version": 1, "is_active": True, "checked": False},
]


def test_urls_use_newest_active_checked_page(monkeypatch):
    monkeypatch.setattr(study_pages.settings, "selfstudy_base_url", "https://selfstudy.example.in/")
    out = asyncio.run(study_pages.study_page_urls(_DB(ROWS), ["c1", "c2", "c3", "c4"]))
    assert out == {"c1": "https://selfstudy.example.in/p1b"}


def test_single_chapter_and_empty_input():
    db = _DB(ROWS)
    assert asyncio.run(study_pages.study_page_url(db, "c2")) is None
    assert asyncio.run(study_pages.study_page_urls(db, [])) == {}
    assert asyncio.run(study_pages.study_page_url(db, "c1")).endswith("/p1b")
