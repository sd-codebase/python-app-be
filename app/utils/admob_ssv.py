"""AdMob server-side verification (SSV) of rewarded ads.

When SSV is set up for an ad unit in the AdMob console, Google calls our callback after a user earns a reward, with a
signed query string. `verify_callback` checks the ECDSA signature against Google's published keys. The signed message is
the raw query string without the trailing `&signature=...&key_id=...` part.
Docs: https://developers.google.com/admob/android/ssv
"""
import base64
import time
from typing import Awaitable, Callable, Dict, Optional
from urllib.parse import parse_qsl

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

KEYS_URL = "https://www.gstatic.com/admob/reward/verifier-keys.json"
_KEY_TTL = 24 * 3600
_cache: Dict[str, object] = {"at": 0.0, "keys": {}}


async def fetch_keys() -> Dict[str, str]:
    """key_id -> PEM public key. Cached for a day; a failed refresh keeps the old keys."""
    if time.time() - float(_cache["at"]) < _KEY_TTL and _cache["keys"]:
        return _cache["keys"]  # type: ignore[return-value]
    try:
        async with httpx.AsyncClient(timeout=8) as client:
            r = await client.get(KEYS_URL)
            r.raise_for_status()
            keys = {str(k["keyId"]): k["pem"] for k in r.json().get("keys", [])}
        if keys:
            _cache.update(at=time.time(), keys=keys)
    except Exception:
        pass
    return _cache["keys"]  # type: ignore[return-value]


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


async def verify_callback(raw_query: str, get_keys: Callable[[], Awaitable[Dict[str, str]]] = fetch_keys) -> Optional[Dict[str, str]]:
    """Return the callback's parameters when the signature is valid, else None."""
    marker = "&signature="
    i = raw_query.find(marker)
    if i < 0:
        return None
    message = raw_query[:i].encode()
    params = dict(parse_qsl(raw_query, keep_blank_values=True))
    sig, key_id = params.get("signature"), params.get("key_id")
    if not sig or not key_id:
        return None
    pem = (await get_keys()).get(str(key_id))
    if not pem:
        return None
    try:
        key = serialization.load_pem_public_key(pem.encode())
        key.verify(_b64url_decode(sig), message, ec.ECDSA(hashes.SHA256()))  # type: ignore[union-attr]
    except (InvalidSignature, ValueError, TypeError):
        return None
    return params
