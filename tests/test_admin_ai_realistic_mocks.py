from app.admin.ai.realistic_mocks import is_realistic_mock

OK = {"total_questions": 180, "attempted": 140, "timed": 180, "max_question_seconds": 300, "time_limit_minutes": 180, "time_taken_seconds": 9000}


def test_a_real_sitting_counts():
    assert is_realistic_mock(OK)


def test_three_hours_on_a_couple_of_questions_does_not():
    assert not is_realistic_mock({**OK, "attempted": 3, "time_taken_seconds": 10800})


def test_each_rule_can_fail_a_mock():
    assert not is_realistic_mock({**OK, "attempted": 80})                      # under half answered
    assert not is_realistic_mock({**OK, "time_taken_seconds": 1500})           # finished in 25 minutes
    assert not is_realistic_mock({**OK, "time_taken_seconds": 12000})          # over the limit
    assert not is_realistic_mock({**OK, "max_question_seconds": 2000})         # one question sat open for 33 minutes
    assert not is_realistic_mock({**OK, "time_suspect": True})                 # server flagged the time
    assert not is_realistic_mock({**OK, "timed": 0})                           # built without time tracking

