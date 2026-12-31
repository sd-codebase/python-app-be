"""Pure rules: code names, suggestions, seat ids. No database, no web layer."""
import re
import secrets
from datetime import datetime

from app.partners.prices import APPS

CODE_RE = re.compile(r"^[A-Z0-9]{4,16}$")
# Seat ids avoid characters that are easy to misread (0/O, 1/I/L)
SEAT_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SEAT_RE = re.compile(r"^[A-Z0-9]{3,6}-[" + SEAT_ALPHABET + r"]{4}-[" + SEAT_ALPHABET + r"]{4}$")


def normalize_code(raw: str) -> str:
    return (raw or "").strip().upper()


def valid_code(code: str) -> bool:
    return bool(CODE_RE.match(code or ""))


def code_candidates(base: str, year: int = None) -> list:
    """Names to offer for `base` (e.g. RAHUL, RAHULNEET, RAHUL27), best first, all valid code names."""
    clean = re.sub(r"[^A-Z0-9]", "", (base or "").upper())
    first = re.sub(r"[^A-Z0-9]", "", ((base or "").split() or [""])[0].upper())
    yy = f"{(year or datetime.utcnow().year) % 100:02d}"
    out = []
    for stem in dict.fromkeys(s for s in (first[:12], clean[:12]) if s):
        for c in (stem, stem + "NEET", stem + "JEE", stem + yy, stem + "MPSC", stem + "CET", stem + "PRO",
                  stem + "STUDY", stem + "10", stem + "50", stem + "99"):
            if valid_code(c) and c not in out:
                out.append(c)
    return out


def random_suffixes(stem: str, n: int) -> list:
    stem = re.sub(r"[^A-Z0-9]", "", (stem or "").upper())[:12] or "CODE"
    return [f"{stem}{secrets.randbelow(900) + 100}" for _ in range(n)]


def new_seat_id(app_for: str) -> str:
    prefix = APPS[app_for][1]
    part = lambda: "".join(secrets.choice(SEAT_ALPHABET) for _ in range(4))  # noqa: E731
    return f"{prefix}-{part()}-{part()}"


def normalize_seat_id(raw: str) -> str:
    return (raw or "").strip().upper()
