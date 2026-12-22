from typing import Optional, Tuple

SLACK_SECONDS = 60


def clamp_time_taken(reported: Optional[int], limit_seconds: int) -> Tuple[Optional[int], bool]:
    """A reported test time cannot be negative or longer than the test's limit (plus a minute of slack).
    Returns (time to store, suspect). With no limit known, only a negative value is corrected."""
    if reported is None:
        return None, False
    if reported < 0:
        return 0, True
    if limit_seconds and reported > limit_seconds + SLACK_SECONDS:
        return limit_seconds, True
    return reported, False
