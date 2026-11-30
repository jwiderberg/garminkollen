import pytest

from garmin_stats import config, history


@pytest.mark.parametrize(
    ("text", "days"),
    [("90", 90), ("90 days", 90), ("1y", 365), ("2 years", 730), ("5Y", 1826), ("5 years", 1826)],
)
def test_parse(text, days):
    assert history.parse(text) == days


@pytest.mark.parametrize("text", ["", "lots", "0", "6 years", "2000 days", "-5"])
def test_parse_rejects(text):
    with pytest.raises(ValueError):
        history.parse(text)


def test_up_to_90_days_is_imported_in_one_go():
    assert [history.foreground_days(d) for d in (30, 90, 365, 1826)] == [30, 90, 30, 30]


def test_background_estimate():
    c = config.load()
    assert history.background_hours(0, c) == 0
    assert history.background_hours(1796, c) == 129  # 14 days an hour
