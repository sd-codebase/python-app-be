"""Which app the current request belongs to. Every database operation is scoped to it."""
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Optional

_current: ContextVar[Optional[str]] = ContextVar("app_id", default=None)


class NoTenant(RuntimeError):
    pass


def current_app_id() -> str:
    app_id = _current.get()
    if not app_id:
        raise NoTenant("No app selected for this operation")
    return app_id


def current_app_id_or_none() -> Optional[str]:
    return _current.get()


def set_app_id(app_id: Optional[str]):
    return _current.set(app_id)


def reset_app_id(token) -> None:
    _current.reset(token)


@contextmanager
def use_app(app_id: str):
    token = _current.set(app_id)
    try:
        yield
    finally:
        _current.reset(token)
