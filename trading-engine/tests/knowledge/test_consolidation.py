from dataclasses import replace

import pandas as pd
import pytest

from knowledge.consolidation import ConsolidationConfig, analyze_consolidations


START = pd.Timestamp("2026-12-10T08:00:00Z")
BAR = pd.Timedelta(minutes=5)
CONFIG = ConsolidationConfig(range_candles=(6,), include_sloping=False)
BOX = [
    (100.5, 101, 100, 100.7),
    (101.3, 102, 101, 101.8),
    (101.5, 101.7, 100, 100.4),
    (100.7, 102, 100.5, 101.8),
    (101.1, 101.5, 100, 100.2),
    (100.7, 102, 100.6, 101.3),
]
BREAK = (101.5, 103.8, 101.4, 103.3)
PAUSE = (103.3, 103.6, 103.0, 103.4)
NEAR = (102.8, 103.0, 102.2, 102.5)
CONFIRM = (102.5, 103.4, 102.4, 103.2)


def scan(rows, config=CONFIG, *, as_of=None, times=None):
    candles = pd.DataFrame(rows, columns=("open", "high", "low", "close"))
    candles["time"] = times if times is not None else pd.date_range(START, periods=len(rows), freq=BAR)
    end = as_of if as_of is not None else candles["time"].iloc[-1] + BAR
    return analyze_consolidations(candles, "M5", end, config)


def test_wick_methods_give_distinct_boundaries_with_an_outlier():
    rows = BOX.copy()
    rows[1] = (101.3, 106, 101, 101.8)
    expected = {"trimmed_wicks": 102, "body_extremes": 101.8}
    for method, upper in expected.items():
        config = replace(CONFIG, boundary_method=method, max_width_multiple=8)
        assert scan(rows, config).active_ranges[0].range.upper == pytest.approx(upper)
    raw = replace(CONFIG, boundary_method="wick_extremes", max_width_multiple=8)
    assert scan(BOX, raw).active_ranges[0].range.upper == 102
    assert not scan(rows, raw).active_ranges

    median = replace(CONFIG, boundary_method="median_band", median_band_multiple=0.65)
    price_range = scan(BOX, median).active_ranges[0].range
    assert price_range.upper == pytest.approx(101 + 0.65 * 1.45)
    assert price_range.lower == pytest.approx(101 - 0.65 * 1.45)


@pytest.mark.parametrize("wait", [0, 2, 5, 10])
@pytest.mark.parametrize("bullish", [True, False])
def test_delayed_near_retest_and_confirmation_in_both_directions(wait, bullish):
    rows = BOX + [BREAK] + [PAUSE] * wait + [NEAR, CONFIRM]
    if not bullish:
        rows = [(202 - o, 202 - l, 202 - h, 202 - c) for o, h, l, c in rows]
    result = scan(rows).recent_breakouts[0]
    assert result.status == "confirmed"
    assert result.direction == ("bullish" if bullish else "bearish")
    assert result.breakout_at == START + 7 * BAR
    assert result.retest_at == START + (8 + wait) * BAR
    assert result.confirmed_at == START + (9 + wait) * BAR
    assert result.retest_type == "near"
    assert result.retest_distance == pytest.approx(0.2)
    assert (result.pause_detected_at == START + 9 * BAR) is (wait >= 2)
    assert result.pause_candle_count == wait


def test_impulse_candles_between_break_and_retest_are_not_a_pause():
    push = (103.8, 105, 103.7, 104.5)
    next_push = (105.2, 106, 105.1, 105.8)
    result = scan(BOX + [BREAK, push, next_push, NEAR, CONFIRM]).recent_breakouts[0]
    assert result.status == "confirmed"
    assert result.pause_candle_count == 0


def test_formation_and_retest_use_closed_candles_and_freeze_the_edges():
    sweep = (101.3, 103.5, 101.2, 101.8)
    rows = BOX + [sweep, BREAK, PAUSE, NEAR, CONFIRM]
    during_break = scan(rows, as_of=START + 7 * BAR + pd.Timedelta(minutes=1))
    swept = during_break.active_ranges[0]
    assert swept.status == "consolidating"
    assert swept.last_upper_sweep_at == START + 7 * BAR
    assert swept.breakout_at is None
    await_retest = scan(rows, as_of=START + 8 * BAR).active_ranges[0]
    assert await_retest.status == "awaiting_retest"
    assert await_retest.breakout_level == 102
    assert await_retest.range == swept.range
    assert scan(rows, as_of=START + 10 * BAR).active_ranges[0].status == "retested"


@pytest.mark.parametrize("low,expected", [(102, "touch"), (101.8, "through"), (101.5, None), (102.5, None)])
def test_exact_near_and_deep_retests_are_distinguished(low, expected):
    retest = (102.8, 103.0, low, 102.8)
    result = scan(BOX + [BREAK, retest]).active_ranges[0]
    assert result.retest_type == expected
    assert result.status == ("retested" if expected else "awaiting_retest")


def test_failed_and_expired_breaks_are_recorded():
    failure = (102.6, 102.7, 101.5, 101.9)
    assert scan(BOX + [BREAK, failure, CONFIRM]).recent_breakouts[0].status == "failed"
    limited = replace(CONFIG, max_retest_candles=2)
    expired = scan(BOX + [BREAK, PAUSE, PAUSE, NEAR], limited).recent_breakouts[0]
    assert expired.status == "expired"
    assert expired.retest_at is None

    end = START + 9 * BAR
    times = [START + index * BAR for index in range(7)] + [end]
    assert scan(BOX + [BREAK, NEAR], times=times).recent_breakouts[0].status == "expired"


def test_confirmation_can_clear_retest_area_or_also_require_break_candle():
    rows = BOX + [BREAK, NEAR, CONFIRM]
    both = replace(CONFIG, confirmation_reference="both")
    assert scan(rows, both).active_ranges[0].status == "retested"
    final = (103.2, 104.1, 103.0, 104)
    confirmed = scan(rows + [final], both).recent_breakouts[0]
    assert confirmed.confirmed_at == START + 10 * BAR


def test_retest_area_can_pause_before_confirmation_and_has_its_own_timeout():
    pause = (102.6, 103.15, 102.2, 102.7)
    rows = BOX + [BREAK, NEAR, pause, pause, CONFIRM]
    assert scan(rows).recent_breakouts[0].confirmed_at == START + 11 * BAR
    limited = replace(CONFIG, max_confirmation_candles=2)
    assert scan(rows, limited).recent_breakouts[0].status == "expired"


@pytest.mark.parametrize("lower_step,upper_step,shape", [
    (0.20, 0, "ascending_triangle"),
    (0, -0.20, "descending_triangle"),
    (0.20, -0.20, "symmetrical_triangle"),
    (0.30, 0.12, "rising_wedge"),
    (-0.12, -0.30, "falling_wedge"),
    (0.15, 0.15, "rising_channel"),
    (-0.15, -0.15, "falling_channel"),
])
def test_detects_sloping_and_contracting_consolidations(lower_step, upper_step, shape):
    rows = []
    for index in range(12):
        low, high = 100 + index * lower_step, 106 + index * upper_step
        close = low + (high - low) * (0.6 if index % 2 else 0.4)
        rows.append((close, high, low, close))
    config = replace(CONFIG, range_candles=(12,), include_sloping=True,
                     min_edge_move_multiple=0.15, edge_contact_multiple=0.2)
    report = scan(rows, config)
    detected = next(pattern.range for pattern in report.active_ranges if pattern.range.shape == shape)
    assert detected.lower_change_per_candle == pytest.approx(lower_step)
    assert detected.upper_change_per_candle == pytest.approx(upper_step)


def test_sloping_retest_can_use_original_break_price_or_project_to_the_retest():
    rows = []
    for index in range(12):
        offset = index * 0.2
        close = 103 + offset + (-0.6 if index % 2 else 0.6)
        rows.append((close, 106 + offset, 100 + offset, close))
    rows += [(108, 110.3, 108, 110), (110.5, 111.2, 110.4, 110.8),
             (110.5, 111.2, 110.4, 110.8), (109.7, 110, 109.1, 109.5)]
    config = replace(CONFIG, range_candles=(12,), include_sloping=True,
                     min_edge_move_multiple=0.15, retest_near_multiple=0.05)
    fixed = scan(rows, config)
    projected = scan(rows, replace(config, retest_reference="projected_edge"))
    fixed_channel = next(item for item in fixed.active_ranges if item.range.shape == "rising_channel")
    projected_channel = next(item for item in projected.active_ranges if item.range.shape == "rising_channel")
    assert fixed_channel.status == "awaiting_retest"
    assert fixed_channel.breakout_level == pytest.approx(108.4)
    assert projected_channel.status == "retested"
    assert projected_channel.retest_level == pytest.approx(109)
    assert projected_channel.retest_type == "near"


def test_one_way_move_and_missing_candles_do_not_form_a_box():
    one_way = [(100 + i, 101 + i, 99 + i, 100 + i) for i in range(8)]
    assert not scan(one_way).active_ranges
    times = [START + index * BAR for index in (0, 1, 2, 4, 5, 6)]
    assert not scan(BOX, times=times).active_ranges
