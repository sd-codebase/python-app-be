from app.utils.credits import DEFAULT_COSTS, merge_costs


def test_defaults_match_the_owner_prices():
    assert DEFAULT_COSTS["chapter"] == {"generate": 3, "review": 2}
    assert DEFAULT_COSTS["subject"] == {"generate": 7, "review": 3}
    assert DEFAULT_COSTS["mock"] == {"generate": 15, "review": 10}
    assert DEFAULT_COSTS["pyq"] == {"generate": 15, "review": 10}


def test_setting_overrides_only_valid_whole_numbers():
    out = merge_costs({"chapter": {"generate": 4, "review": "x"}, "mock": {"review": True}, "bogus": {"generate": 1}, "pyq": {"generate": -1}})
    assert out["chapter"] == {"generate": 4, "review": 2}
    assert out["mock"] == {"generate": 15, "review": 10}
    assert out["pyq"] == {"generate": 15, "review": 10}
    assert "bogus" not in out


def test_default_table_is_not_mutated():
    merge_costs({"chapter": {"generate": 99}})
    assert DEFAULT_COSTS["chapter"]["generate"] == 3
