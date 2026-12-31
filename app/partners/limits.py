"""Small in-memory rate limits (one service process). Key -> recent hit times."""
import time
from collections import defaultdict, deque


class Window:
    def __init__(self, limit: int, seconds: float):
        self.limit, self.seconds = limit, seconds
        self.hits = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        q = self.hits[key]
        while q and now - q[0] >= self.seconds:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True

    def reset(self) -> None:
        self.hits.clear()


# OTP: per phone and per IP
otp_per_phone = Window(5, 3600)
otp_per_ip = Window(20, 3600)
# Code checks: per student IP (sent by the app backend) and for all callers together
code_check_per_ip = Window(10, 60)
code_check_all = Window(600, 60)


def reset_all() -> None:
    for w in (otp_per_phone, otp_per_ip, code_check_per_ip, code_check_all):
        w.reset()
