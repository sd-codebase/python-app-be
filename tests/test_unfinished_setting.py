import asyncio

import pytest
from fastapi import HTTPException

from app.utils.unfinished_limit import ensure_can_start_new


class _Coll:
    def __init__(self, doc=None, count=0):
        self.doc, self.count = doc, count

    async def find_one(self, *a, **k):
        return self.doc

    async def count_documents(self, *a, **k):
        return self.count

    def find(self, *a, **k):
        async def gen():
            if False:
                yield
        return gen()


class _Db:
    def __init__(self, setting=None, unfinished=0):
        self.feature_flags = _Coll(setting)
        self.generated_tests = _Coll(count=unfinished)
        self.pyq_attempts = _Coll()


def run(db):
    return asyncio.run(ensure_can_start_new(db, "u1"))


def test_default_limit_is_five():
    run(_Db(unfinished=4))
    with pytest.raises(HTTPException) as e:
        run(_Db(unfinished=5))
    assert e.value.status_code == 400 and "5 or more" in e.value.detail


def test_setting_changes_the_limit_and_message():
    s = {"key": "max_unfinished_tests", "type": "int", "value": 8}
    run(_Db(s, unfinished=7))
    with pytest.raises(HTTPException) as e:
        run(_Db(s, unfinished=8))
    assert "8 or more" in e.value.detail
