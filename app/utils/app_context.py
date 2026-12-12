"""Decide which app a request is for, before any route runs."""
from urllib.parse import parse_qs

from starlette.responses import JSONResponse

from app.pg.apps import resolve_host, resolve_key
from app.tenant import reset_app_id, set_app_id


def resolve_app(scope) -> str | None:
    """Old hosts (neet.entrancemocktest.in) name the app. New clients send X-App-Key.
    The question renderer may pass ?appFor=. A key that contradicts an old host is refused."""
    headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
    by_host = resolve_host(headers.get("host"))
    key = headers.get("x-app-key")
    if not key:
        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        key = (query.get("appFor") or query.get("app") or [None])[0]
    by_key = resolve_key(key)
    if key and not by_key:
        return None
    if by_host and by_key and by_host != by_key:
        return None
    return by_key or by_host


class AppContextMiddleware:
    """Plain ASGI, so the value also reaches the route and its background tasks."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] == "OPTIONS" or not scope["path"].startswith("/api/"):
            return await self.app(scope, receive, send)
        app_id = resolve_app(scope)
        if not app_id:
            response = JSONResponse({"data": None, "message": "Unknown app"}, status_code=400)
            return await response(scope, receive, send)
        token = set_app_id(app_id)
        try:
            await self.app(scope, receive, send)
        finally:
            reset_app_id(token)
