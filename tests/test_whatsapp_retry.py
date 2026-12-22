import asyncio

import httpx

import app.utils.whatsapp as wa


class Reply:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        return self._body


def run(replies):
    """Send one OTP while WhatsApp answers with `replies` in turn; returns (result, number of calls)."""
    calls = []
    queue = list(replies)

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, *a, **k):
            calls.append(1)
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item

    wa.settings.notification_mode = "production"
    wa.RETRY_DELAYS = (0, 0)
    real = wa.httpx.AsyncClient
    wa.httpx.AsyncClient = lambda *a, **k: FakeClient()
    try:
        return asyncio.run(wa.send_whatsapp_otp("919999999999", "123456")), len(calls)
    finally:
        wa.httpx.AsyncClient = real
        wa.settings.notification_mode = "development"


OK = Reply(200, {})
SOMETHING = Reply(500, {"error": {"code": 131000, "message": "Something went wrong"}})
UNAVAILABLE = Reply(400, {"error": {"code": 2, "is_transient": True}})
BAD_TEMPLATE = Reply(400, {"error": {"code": 132018}})


def test_works_first_time():
    assert run([OK]) == (True, 1)


def test_temporary_faults_are_retried():
    assert run([SOMETHING, OK]) == (True, 2)
    assert run([UNAVAILABLE, SOMETHING, OK]) == (True, 3)
    assert run([httpx.ConnectTimeout("slow"), OK]) == (True, 2)


def test_gives_up_after_three_tries():
    assert run([SOMETHING, SOMETHING, SOMETHING]) == (False, 3)


def test_real_errors_are_not_retried():
    assert run([BAD_TEMPLATE]) == (False, 1)
