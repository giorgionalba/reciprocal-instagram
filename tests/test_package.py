from reciprocal import config


def test_safety_limits_match_spec():
    assert config.DAILY_UNFOLLOW_LIMIT is None
    assert (config.MIN_PAUSE_SECONDS, config.MAX_PAUSE_SECONDS) == (0, 0)
