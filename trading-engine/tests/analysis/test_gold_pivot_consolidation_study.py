from dataclasses import replace

import pandas as pd

from analysis.gold_pivot_consolidation_study import BAR, linked, phase_at, same_close_signals
from knowledge.consolidation import ConsolidationRange, RangeObservation


BREAKOUT_AT = pd.Timestamp("2026-11-17T08:00:00Z")
PRICE_RANGE = ConsolidationRange("trimmed_wicks", "rectangle", 6, BREAKOUT_AT - 7 * BAR,
                                 BREAKOUT_AT - BAR, 100, 102, 0, 0, 2)
BREAKOUT = RangeObservation(PRICE_RANGE, "awaiting_retest", BREAKOUT_AT, direction="bullish",
                            breakout_at=BREAKOUT_AT, breakout_level=102)


def test_phase_ignores_events_from_later_candles():
    retest = BREAKOUT_AT + 5 * BAR
    confirmed = BREAKOUT_AT + 7 * BAR
    observation = replace(BREAKOUT, status="confirmed", retest_at=retest,
                          confirmed_at=confirmed, updated_at=confirmed)
    assert phase_at(observation, BREAKOUT_AT - BAR) is None
    assert phase_at(observation, BREAKOUT_AT) == "breakout"
    assert phase_at(observation, retest) == "retested"
    assert phase_at(observation, confirmed) == "confirmed"

    source = {retest: "early pivot", confirmed: "later pivot"}
    detected = {("Gold", stamp): (observation,) for stamp in source}
    assert same_close_signals("Gold", source, detected, {"confirmed"}) == {confirmed: "later pivot"}


def test_future_failure_cannot_remove_a_retest_seen_at_the_signal_close():
    retest = BREAKOUT_AT + BAR
    failed = BREAKOUT_AT + 2 * BAR
    observation = replace(BREAKOUT, status="failed", retest_at=retest, updated_at=failed)
    assert phase_at(observation, retest) == "retested"
    assert phase_at(observation, failed) is None


def test_link_requires_same_direction_and_proximity_in_time_and_price():
    assert linked(BREAKOUT, BREAKOUT_AT + 3 * BAR, 104, "bullish")
    assert not linked(BREAKOUT, BREAKOUT_AT + 4 * BAR, 104, "bullish")
    assert not linked(BREAKOUT, BREAKOUT_AT + 3 * BAR, 104.1, "bullish")
    assert not linked(BREAKOUT, BREAKOUT_AT + 3 * BAR, 104, "bearish")
