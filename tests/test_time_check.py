from app.utils.time_check import clamp_time_taken


def test_normal_time_is_kept():
    assert clamp_time_taken(1200, 3600) == (1200, False)
    assert clamp_time_taken(3650, 3600) == (3650, False)  # within the minute of slack


def test_too_long_is_cut_to_the_limit():
    assert clamp_time_taken(99999, 3600) == (3600, True)


def test_negative_and_missing():
    assert clamp_time_taken(-5, 3600) == (0, True)
    assert clamp_time_taken(None, 3600) == (None, False)
    assert clamp_time_taken(100000, 0) == (100000, False)  # no limit known
