from slowapi import Limiter
from slowapi.util import get_remote_address

from app import tenant


def app_and_address(request) -> str:
    """Limits count per app, as they did when each app had its own server: one school or home
    network using several apps does not share one allowance."""
    return f"{tenant.current_app_id_or_none() or '-'}:{get_remote_address(request)}"


limiter = Limiter(key_func=app_and_address)
