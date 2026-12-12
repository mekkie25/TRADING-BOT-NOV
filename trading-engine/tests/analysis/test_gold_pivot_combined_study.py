from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace

from analysis.gold_pivot_combined_study import (
    REFERENCE_ENTRY, consistently_weak_weekdays, entry_matches, weekday_review,
)


def test_range_confirmation_stacks_with_the_calendar_and_volatility_checks():
    rule = replace(REFERENCE_ENTRY, omit_weekdays=("Monday",), entry_minutes=(30, 90),
                   volatility=("High",), range_stage="retested", advancing=True)
    passing = {"monthDay": 20, "weekday": "Tuesday", "londonMinute": 35, "volatility": "High",
               "rangeStage": "confirmed", "advancingClose": True}
    assert entry_matches(rule, passing)
    for exclusion in ({"monthDay": 21}, {"weekday": "Monday"}, {"londonMinute": 30},
                      {"volatility": "Extreme"}, {"rangeStage": "breakout"}, {"advancingClose": False}):
        assert not entry_matches(rule, {**passing, **exclusion})


def test_weak_weekdays_need_two_earlier_samples_and_ignore_2026():
    trades = []
    facts = {}
    for weekday, year, count, returns in (
        ("Monday", 2024, 5, -1), ("Monday", 2025, 5, -1), ("Monday", 2026, 10, 10),
        ("Tuesday", 2024, 6, -1), ("Tuesday", 2025, 3, -1), ("Tuesday", 2026, 10, -10),
    ):
        for day in range(1, 1 + count):
            stamp = datetime(year, 7, day, 8 + (weekday == "Tuesday"), tzinfo=timezone.utc)
            facts[stamp] = {"weekday": weekday}
            trades.append(SimpleNamespace(exit_time=stamp, entry_time=stamp, signal_time=stamp, pnl=returns, r_multiple=returns))
    review = weekday_review(trades, facts)
    assert consistently_weak_weekdays(review) == ("Monday",)
    assert [group["trades"] for group in review["Monday"]] == [5, 5]
