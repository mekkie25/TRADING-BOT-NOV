from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from analysis.gold_first_five_conditions import EntryAndExitReplay, EntryFacts, Trial, entry_matches, train_rank
from analysis.gold_first_five_trade_review import CalendarReplay, Rule, TimedExitSimulator, liquidation_r, minute_path, weekday_trials
from analysis.gold_asia_fade_study import AsiaStudyReplay, AsiaTrial, BASELINE, sensitivity_trials, weekday_rules
from analysis.gold_grids_study import BASELINE as GRID_BASELINE
from analysis.gold_grids_study import FIXED_STOP as GRID_FIXED_STOP
from analysis.gold_grids_study import GridReplay, GridWinReplay, confirmation_facts, grid_geometry, qualifying_win_trials, win_stats
from analysis.gold_grids_selection_study import (
    JOHANNESBURG, NEW_YORK, directional_breaks, grid_level_kind, in_new_york_entry_window, next_clock_cutoff, score_checks,
)
from analysis.gold_orb_study import BASELINE as ORB_BASELINE
from analysis.gold_orb_study import OrbReplay, second_close_profile
from analysis.gold_pivot_context_study import pivot_obstacles, preparation, prior_period_levels
from analysis.gold_pivot_retest_study import BASELINE as PIVOT_BASELINE
from analysis.gold_pivot_retest_study import PivotReplay, retest_measurements
from analysis.two_gs_exit_followup import (
    AsiaBoundaryReplay,
    DirectionalReclaimReplay,
    RUNNER_PARTIAL,
    RiskTargetReplay,
    daily_candle_ranges,
    volatility_at_signals,
)
from analysis.two_gs_exit_study import (
    CHECK_START,
    VolatilityStopReplay,
    recorded_signals,
    summarize_period,
    volatility_at_close,
)
from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, BacktestSimulator


@pytest.mark.parametrize("next_close, gap, expected", [(2031, 5, True), (2029, 5, False), (2031, 10, False)])
def test_gold_orb_second_close_requires_the_next_contiguous_bar_outside_the_box(next_close, gap, expected):
    stamp = pd.Timestamp("2026-04-07T13:35:00Z").to_pydatetime()
    following = stamp + timedelta(minutes=gap)
    signal = Signal(
        direction=Direction.BUY, session="New York", close_exit_level=2030,
        sl_mode="structural", stop_distance=6.0, structural_stop_price=2025.0,
        average_candle_size=4.0,
    )
    original = SimpleNamespace(signals={stamp: signal}, stops={following: 2028.0}, kills=set())
    candles = pd.DataFrame({"time": [following - timedelta(minutes=5)], "close": [next_close]})

    confirmed = second_close_profile(original, candles, {})

    assert set(confirmed.signals) == ({following} if expected else set())
    assert original.signals == {stamp: signal}
    if expected:
        assert confirmed.signals[following].structural_stop_price == pytest.approx(2026.8)
        assert confirmed.signals[following].close_exit_level == signal.close_exit_level


def test_gold_orb_stop_only_changes_initial_distance_and_keeps_managed_exits():
    stamp = pd.Timestamp("2026-04-07T13:35:00Z")
    signal = Signal(
        direction=Direction.BUY, session="New York", close_exit_level=2030,
        sl_mode="structural", structural_stop_price=2025.0, stop_distance=6.0, tp_mode="open",
    )
    strategy = SimpleNamespace(on_bar=lambda context: signal, trailing_stop=lambda timestamp, direction: 2028)
    data = SimpleNamespace(
        profiles={ORB_BASELINE.profile: strategy},
        facts={ORB_BASELINE.profile: {stamp: EntryFacts("New York", "BUY", "Tuesday", 5, "High", 0.7, 2)}},
        ranges={"today + previous trading date": {stamp: 2.5}},
    )
    trial = replace(ORB_BASELINE, stop="3× today + previous trading date")
    managed = OrbReplay(data, trial, Rule("Reference"))
    stopped = managed.on_bar(SimpleNamespace(current_time=stamp))

    assert stopped.stop_distance == 7.5
    assert stopped.tp_mode == "open"
    assert stopped.close_exit_level == signal.close_exit_level
    assert managed.trailing_stop(stamp, signal.direction) == 2028

    bracket = OrbReplay(data, replace(trial, target_r=1.0, management="Bracket only"), Rule("Reference"))
    bracket_signal = bracket.on_bar(SimpleNamespace(current_time=stamp))
    assert bracket_signal.target_r_multiple == 1.0
    assert bracket_signal.close_exit_level is None
    assert bracket.trailing_stop is None


@pytest.mark.parametrize("target_r", [None, 1.5])
def test_grid_fixed_stop_is_in_gold_price_units_and_keeps_target_selectable(target_r):
    stamp = pd.Timestamp("2026-04-07T13:35:00Z")
    original = Signal(
        direction=Direction.BUY, session="New York", sl_mode="structural", tp_mode="structural",
        stop_distance=3.0, structural_stop_price=2027.5, structural_target_price=2035.0,
    )
    data = SimpleNamespace(
        profiles={GRID_BASELINE.profile: SimpleNamespace(on_bar=lambda context: original)},
        facts={GRID_BASELINE.profile: {stamp: EntryFacts("New York", "BUY", "Tuesday", 5, "High", 0.7, 2)}},
        fixed_stop=2.50,
    )
    trial = replace(GRID_BASELINE, stop=GRID_FIXED_STOP, target_r=target_r)
    signal = GridReplay(data, trial, Rule("Reference")).on_bar(SimpleNamespace(current_time=stamp))

    assert signal.sl_mode == "fixed"
    assert signal.stop_distance == 2.50
    assert original.stop_distance == 3.0
    if target_r is None:
        assert signal.tp_mode == "structural"
        assert signal.structural_target_price == 2035.0
    else:
        assert signal.tp_mode == "risk_multiple"
        assert signal.target_r_multiple == target_r


@pytest.mark.parametrize("direction, close, stop", [
    (Direction.BUY, 2031.25, 2027.3),
    (Direction.SELL, 2028.75, 2032.7),
])
def test_grid_geometry_measures_signal_stretch_and_cost_adjusted_reward_in_both_directions(direction, close, stop):
    signal = Signal(direction=direction, structural_stop_price=stop, stop_distance=3.95, average_candle_size=2.0)
    geometry = grid_geometry(signal, close, grid=5.0, stop_offset=2.7, round_trip_cost=0.57)

    assert geometry["line"] == pytest.approx(2030.0)
    assert geometry["stretch"] == pytest.approx(0.25)
    assert geometry["reward"] == pytest.approx((3.75 - 0.57) / (3.95 + 0.57))
    assert geometry["spacing"] == pytest.approx(2.5)


@pytest.mark.parametrize("direction, initial_stop, widened_stop", [
    (Direction.BUY, 2026.0, 2025.0),
    (Direction.SELL, 2034.0, 2035.0),
])
def test_grid_stop_widening_moves_only_the_structural_stop(direction, initial_stop, widened_stop):
    stamp = pd.Timestamp("2026-04-07T13:35:00Z")
    original = Signal(
        direction=direction, sl_mode="structural", tp_mode="structural", stop_distance=4.0,
        structural_stop_price=initial_stop, structural_target_price=2030.0,
    )
    data = SimpleNamespace(
        profiles={GRID_BASELINE.profile: SimpleNamespace(on_bar=lambda context: original)},
        facts={GRID_BASELINE.profile: {stamp: EntryFacts("New York", direction.value, "Tuesday", 5, "High", 0.7, 2)}},
    )
    trial = replace(GRID_BASELINE, stop_scale=1.25)
    signal = GridReplay(data, trial, Rule("Reference")).on_bar(SimpleNamespace(current_time=stamp))

    assert signal.stop_distance == 5.0
    assert signal.structural_stop_price == widened_stop
    assert signal.structural_target_price == original.structural_target_price
    assert original.structural_stop_price == initial_stop


@pytest.mark.parametrize("session, minutes, target_r", [
    ("London", 30, 2.0), ("London", 35, 2.0),
    ("New York", 30, 3.0), ("New York", 35, 3.0),
])
def test_grid_late_entry_targets_start_at_minute_35_and_keep_the_structural_stop(session, minutes, target_r):
    stamp = pd.Timestamp("2026-04-07T13:35:00Z")
    original = Signal(
        direction=Direction.BUY, session=session, sl_mode="structural", tp_mode="structural",
        stop_distance=4.0, structural_stop_price=2026.0, structural_target_price=2035.0,
    )
    data = SimpleNamespace(
        profiles={GRID_BASELINE.profile: SimpleNamespace(on_bar=lambda context: original)},
        facts={GRID_BASELINE.profile: {stamp: EntryFacts(session, "BUY", "Tuesday", minutes, "High", 0.7, 2)}},
    )
    trial = replace(GRID_BASELINE, entry="35 minutes or later", target_r=target_r)
    signal = GridReplay(data, trial, Rule("Reference")).on_bar(SimpleNamespace(current_time=stamp))

    if minutes == 30:
        assert signal is None
        return
    assert signal.tp_mode == "risk_multiple"
    assert signal.target_r_multiple == target_r
    assert signal.structural_stop_price == original.structural_stop_price
    assert signal.stop_distance == original.stop_distance


@pytest.mark.parametrize("direction, rejection, confirmation, target", [
    (Direction.BUY, (103, 104, 100, 103), (103, 105, 102, 105), 105),
    (Direction.SELL, (97, 100, 96, 97), (97, 98, 95, 95), 95),
])
def test_grid_win_confirmation_features_mirror_long_and_short(direction, rejection, confirmation, target):
    signal = Signal(direction=direction, structural_target_price=target, average_candle_size=2.0)
    facts = confirmation_facts(signal, rejection, confirmation, {"line": 100, "grid": 5})

    assert facts == {
        "rejectionWick": 0.75, "signedBody": pytest.approx(2 / 3), "closeLocation": 1,
        "advances": True, "relativeRange": 1.5, "targetAtGrid": True,
    }


def test_grid_win_filter_requires_each_pre_entry_condition():
    stamp = pd.Timestamp("2026-04-07T13:35:00Z")
    original = Signal(direction=Direction.BUY, session="New York", sl_mode="structural")
    data = SimpleNamespace(
        profiles={GRID_BASELINE.profile: SimpleNamespace(on_bar=lambda context: original)},
        facts={GRID_BASELINE.profile: {stamp: EntryFacts("New York", "BUY", "Tuesday", 35, "High", 0.6, 2)}},
        win_facts={stamp: {"advances": True, "signedBody": 0.49}},
    )
    trial = replace(GRID_BASELINE, entry="Confirmation close advances toward target + Confirmation body at least 50% in trade direction")
    replay = GridWinReplay(data, trial, Rule("Reference"))
    context = SimpleNamespace(current_time=stamp)

    assert replay.on_bar(context) is None
    data.win_facts[stamp]["signedBody"] = 0.5
    assert replay.on_bar(context) is original


def test_grid_fast_win_requires_net_profit_within_two_candles():
    rows = [
        {"pnl": 1, "r": 0.5, "durationMinutes": 10},
        {"pnl": 2, "r": 1.0, "durationMinutes": 15},
        {"pnl": -3, "r": -1.0, "durationMinutes": 5},
    ]
    stats = win_stats(rows)
    assert stats["fastWins"] == 1
    assert stats["fastWinRate"] == pytest.approx(1 / 3)
    assert stats["wins"] == 2


def test_grid_win_grade_requires_both_cost_levels_and_adequate_positive_periods():
    trial = {"entry": "Confirmation close advances toward target", "target_r": 3}
    period = {"trades": 30, "netReturnPercent": 2.0, "expectancyR": 0.04}
    saved = {"trial": trial, "costs": "saved", "train": period, "check": period}
    stress = {**saved, "costs": "50% higher"}

    assert qualifying_win_trials([saved]) == []
    assert qualifying_win_trials([saved, {**stress, "check": {**period, "trades": 29}}]) == []
    assert qualifying_win_trials([saved, {**stress, "train": {**period, "netReturnPercent": -0.5}}]) == []
    assert qualifying_win_trials([saved, stress]) == [trial]


@pytest.mark.parametrize("level, expected", [
    (2400, "Whole hundred"), (2450, "Half hundred"), (2425, "Quarter hundred"),
    (2475, "Quarter hundred"), (2460, "Other $10 line"), (2435, "Other $5 line"),
])
def test_gold_grid_level_categories_are_exclusive(level, expected):
    assert grid_level_kind(level) == expected


def test_gold_grid_break_uses_the_previous_confirmed_swing():
    above, _ = directional_breaks(
        pd.Series([98, 101, 103, 107]), pd.Series([100, 105, 105, 110]),
    )

    assert above.tolist() == [False, True, False, True]


def test_gold_grid_clock_uses_local_session_time_and_the_next_cutoff():
    entered = pd.Timestamp("2026-07-13T14:05:00Z").to_pydatetime()
    assert in_new_york_entry_window(entered)
    assert next_clock_cutoff(entered, NEW_YORK, 16) == pd.Timestamp("2026-07-13T20:00:00Z")
    assert next_clock_cutoff(entered, JOHANNESBURG, 1) == pd.Timestamp("2026-07-13T23:00:00Z")
    assert not in_new_york_entry_window(pd.Timestamp("2026-07-13T14:00:00Z").to_pydatetime())


def test_gold_grid_quality_score_uses_distinct_training_families():
    rows = [
        {"condition": "High", "family": "volatility", "trainingEdge": 0.3},
        {"condition": "Skip Extreme", "family": "volatility", "trainingEdge": 0.6},
        {"condition": "Skip days 8–14", "family": "week", "trainingEdge": 0.4},
        {"condition": "Quarter levels", "family": "level", "trainingEdge": None},
        {"condition": "Ranging", "family": "consolidation", "trainingEdge": -0.1},
    ]
    assert score_checks(rows) == ("Skip Extreme", "Skip days 8–14")


@pytest.mark.parametrize("direction, candles, previous", [
    (Direction.BUY, (2000.4, 2001.0), 2000.5),
    (Direction.SELL, (1999.6, 1999.0), 1999.5),
])
def test_gold_pivot_retest_measurements_mirror_long_and_short(direction, candles, previous):
    signal = Signal(
        direction=direction, average_candle_size=2.0, close_exit_level=2000.0,
        stop_distance=1.5, target_distance=6.0,
    )

    assert retest_measurements(signal, candles, previous) == {
        "advanceAcs": 0.25, "bodyAcs": pytest.approx(0.3), "distanceFromPivotAcs": 0.5,
        "initialStopAcs": 0.75, "targetDistanceR": 4.0,
    }


def test_gold_pivot_wider_initial_stop_keeps_the_close_invalidation_and_target():
    stamp = pd.Timestamp("2026-04-07T08:35:00Z")
    original = Signal(
        direction=Direction.BUY, session="London", sl_mode="structural", tp_mode="structural",
        structural_stop_price=2026.0, close_exit_level=2030.0, structural_target_price=2035.0,
        stop_distance=4.0,
    )
    data = SimpleNamespace(
        profiles={PIVOT_BASELINE.profile: SimpleNamespace(on_bar=lambda context: original)},
        facts={PIVOT_BASELINE.profile: {stamp: EntryFacts("London", "BUY", "Tuesday", 35, "High", 0.7, 2)}},
    )
    replay = PivotReplay(data, replace(PIVOT_BASELINE, stop_scale=1.25), Rule("Reference"))
    signal = replay.on_bar(SimpleNamespace(current_time=stamp))

    assert signal.stop_distance == 5.0
    assert signal.structural_stop_price == 2025.0
    assert signal.close_exit_level == original.close_exit_level
    assert signal.structural_target_price == original.structural_target_price


def test_pivot_context_uses_the_last_complete_available_period():
    periods = pd.Series(pd.PeriodIndex(["2023-12", "2024-01", "2024-02", "2024-04", "2024-05"], freq="M"))
    candles = pd.DataFrame({"high": [30, 100, 150, 250, 300], "low": [10, 80, 130, 230, 280],
                            "close": [20, 90, 140, 240, 290]})
    result = prior_period_levels(candles, periods, "D1")

    assert result["P"].isna().tolist() == [True, True, False, True, False]
    assert result["P"].iat[2] == 90
    assert result["P"].iat[4] == 240


def test_pivot_context_tracks_only_levels_between_entry_and_target():
    levels = {"weekly": {"P": 103, "R1": 110, "S1": 98}, "monthly": {"P": 105}}
    buy = pivot_obstacles(levels, 100, 110, 98, 1)
    sell = pivot_obstacles(levels, 108, 101, 110, -1)

    assert [(row["period"], row["price"], row["distanceR"]) for row in buy] == [
        ("weekly", 103, 1.5), ("monthly", 105, 2.5),
    ]
    assert [(row["period"], row["price"], row["distanceR"]) for row in sell] == [
        ("monthly", 105, 1.5), ("weekly", 103, 2.5),
    ]


def test_pivot_context_separates_retest_area_breakout_close_and_breakout_wick():
    bars = [(99.4, 98.8, 99.0)] * 12 + [(101.5, 98.9, 101.0), (100.7, 99.9, 100.4), (101.3, 100.3, 101.2)]
    candles = pd.DataFrame(bars, columns=["high", "low", "close"])
    candles["time"] = pd.date_range("2026-04-07T07:00:00Z", periods=len(candles), freq="5min")
    facts = preparation(candles, 14, 100, 1, 2, 12, [90, 95, 100, 105])

    assert facts["confirmationBeyondRetestArea"]
    assert facts["confirmationBeyondBreakoutClose"]
    assert not facts["confirmationBeyondBreakoutWick"]
    assert facts["consolidatingApproach"] is True
    assert facts["allApproachClosesInAdjacentDailyBand"]
    assert facts["extendedApproach"] is False


def test_m5_size_uses_completed_candles_and_a_full_seven_day_window():
    times = pd.date_range("2025-12-20", periods=2020, freq="5min", tz="UTC")
    candles = pd.DataFrame({"time": times, "high": 2.0, "low": 1.0})
    candles.loc[2017, "high"] = 22.0
    sizes = volatility_at_close(candles)
    first_full_week = times[2016] + pd.Timedelta(minutes=5)

    assert pd.isna(sizes["last_20_m5"].iloc[18])
    assert sizes["last_20_m5"].iloc[19] == 1.0
    assert pd.isna(sizes["trailing_7_days_m5"].iloc[2015])
    assert sizes["last_20_m5"].loc[first_full_week] == 1.0
    assert sizes["trailing_7_days_m5"].loc[first_full_week] == 1.0
    assert sizes["last_20_m5"].iloc[2017] == 2.0
    assert sizes["trailing_7_days_m5"].iloc[2017] == pytest.approx(1.0 + 20.0 / 2016)


def test_period_equity_and_trade_statistics_at_the_check_boundary():
    before = CHECK_START - timedelta(minutes=5)
    after = CHECK_START + timedelta(minutes=5)
    end = CHECK_START + timedelta(minutes=10)
    equity = [(before, 100.0), (CHECK_START, 110.0), (after, 99.0), (end, 121.0)]
    trades = [(before, CHECK_START, 10.0, 1.0), (before, after, -11.0, -1.0), (after, end, 22.0, 2.0)]

    train = summarize_period(equity, trades, False)
    check = summarize_period(equity, trades, True)

    assert train["trades"] == check["trades"] == 1
    assert train["expectancyR"] == 1.0
    assert check["expectancyR"] == 2.0
    assert check["netReturnPercent"] == pytest.approx(10.0)
    assert check["maxDrawdownPercent"] == pytest.approx(10.0)


def test_recorded_signals_keeps_opportunities_changed_exit_timing_can_unlock():
    later = CHECK_START + timedelta(minutes=5)
    spread_rejected = CHECK_START + timedelta(minutes=10)
    saved = {
        "trades": [{"signalTime": CHECK_START.isoformat(), "direction": "BUY"}],
        "skippedSignals": [
            {"signalTime": later.isoformat(), "direction": "SELL", "reason": "position_already_open"},
            {"signalTime": spread_rejected.isoformat(), "direction": "BUY", "reason": "spread_above_strategy_limit"},
        ],
    }

    assert recorded_signals(saved) == {CHECK_START: Direction.BUY, later: Direction.SELL}


def test_stop_only_replay_preserves_the_original_signal_management():
    original = Signal(
        direction=Direction.BUY, sl_mode="structural", tp_mode="risk_multiple",
        target_r_multiple=3.0, close_exit_level=95.0, break_even_rule="after_partial",
    )
    close_exit = lambda *_: "original_exit"
    strategy = SimpleNamespace(on_bar=lambda _: original, close_exit=close_exit)
    replay = VolatilityStopReplay(strategy, {CHECK_START: 2.0}, 3.0)

    updated = replay.on_bar(SimpleNamespace(current_time=CHECK_START))

    assert updated.sl_mode == "volatility_scaled"
    assert updated.stop_distance == 6.0
    assert updated.tp_mode == original.tp_mode
    assert updated.target_r_multiple == 3.0
    assert updated.close_exit_level == 95.0
    assert updated.break_even_rule == "after_partial"
    assert replay.close_exit is close_exit
    assert original.sl_mode == "structural"


@pytest.mark.parametrize("direction,side", [(Direction.BUY, 1), (Direction.SELL, -1)])
def test_asia_runner_caps_eq_and_executes_the_boundary_partial_before_the_runner(direction, side):
    candles = pd.DataFrame({
        "time": pd.date_range(CHECK_START, periods=3, freq="5min"),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
    })
    strategy = SimpleNamespace(timeframe="M5", symbols=["US30"])
    config = BacktestConfig(
        pip_size=1, pip_value_per_lot=1, spread_pips=0, slippage_pips=0, commission_per_lot_per_side=0,
        exit_mode="strategy", apply_live_risk_rules=False, minimum_lots=0.1, lot_step=0.1,
    )
    boundary, eq = 100 + side * 10, 100 + side * 12
    signal = Signal(
        direction=direction, sl_mode="fixed", stop_distance=5.0, tp_mode="structural",
        structural_target_price=eq, target_candidates=[eq, boundary], use_r_fallback=True,
        partial_exit_percentages=(50.0, 0.0), partial_targets_from_levels=True,
    )
    plain = AsiaBoundaryReplay(candles, strategy, 1000, 1, "US30", config)
    runner = AsiaBoundaryReplay(candles, strategy, 1000, 1, "US30", config, leave_runner=True)
    entry_bar = SimpleNamespace(time=candles["time"].iat[1], open=100.0)
    original = plain._open_position(signal, 1.0, CHECK_START, entry_bar)
    trade = runner._open_position(signal, 1.0, CHECK_START, entry_bar)

    assert original.tp_price == boundary
    assert original.partial_targets == []
    assert trade.tp_price == 100 + side * 12.5
    assert trade.partial_targets == [(boundary, 80.0, RUNNER_PARTIAL)]
    assert signal.target_candidates == [eq, boundary]

    boundary_bar = SimpleNamespace(
        time=candles["time"].iat[1], open=100.0, high=max(101.0, boundary),
        low=min(99.0, boundary), close=boundary,
    )
    runner._process_exits(trade, boundary_bar)
    assert trade.exit_fills[0].reason == RUNNER_PARTIAL
    assert trade.exit_fills[0].size_lots == 1.6
    assert trade.remaining_lots == 0.4
    assert runner.open_trade is trade


def test_directional_reclaim_uses_the_same_just_closed_candle():
    candles = pd.DataFrame({
        "time": pd.date_range(CHECK_START, periods=2, freq="5min"),
        "open": [100.0, 100.0], "close": [99.0, 101.0],
    })
    signal = Signal(direction=Direction.BUY)
    replay = DirectionalReclaimReplay(SimpleNamespace(on_bar=lambda _: signal), candles, "M5")

    assert replay.on_bar(SimpleNamespace(current_time=CHECK_START)) is None
    assert replay.on_bar(SimpleNamespace(current_time=CHECK_START + timedelta(minutes=5))) is None
    assert replay.on_bar(SimpleNamespace(current_time=CHECK_START + timedelta(minutes=10))) is signal


def test_daily_ranges_use_completed_candles_and_the_previous_date_with_data():
    times = pd.to_datetime([
        "2026-01-02T16:00:00Z", "2026-01-02T16:05:00Z",
        "2026-01-05T14:30:00Z", "2026-01-05T14:35:00Z",
    ])
    candles = pd.DataFrame({
        "time": times, "open": 100.0, "high": [102.0, 104.0, 108.0, 120.0],
        "low": 100.0, "close": 101.0,
    })
    first_monday_close = times[2] + timedelta(minutes=5)

    assert daily_candle_ranges(candles, "M5", 1)[first_monday_close] == 8.0
    assert daily_candle_ranges(candles, "M5", 2)[first_monday_close] == pytest.approx(14.0 / 3)
    assert daily_candle_ranges(candles.iloc[:-1], "M5", 2)[first_monday_close] == pytest.approx(14.0 / 3)


def test_volatility_at_signal_uses_the_existing_closed_candle_rank():
    times = pd.date_range(CHECK_START, periods=61, freq="5min")
    candles = pd.DataFrame({"time": times, "high": 101.0, "low": 100.0})
    candles.loc[59:, "high"] = 110.0
    warmup, normal, extreme = (times[index] + timedelta(minutes=5) for index in (0, 49, 59))
    selected = {warmup, normal, extreme}

    expected = {warmup: "Unknown", normal: "Normal", extreme: "Extreme"}
    assert volatility_at_signals(candles, "M5", selected) == expected
    assert volatility_at_signals(candles.iloc[:-1], "M5", selected) == expected


@pytest.mark.parametrize("regime,multiple", [("Normal", 1), ("High", 2), ("Extreme", 3), ("Unknown", 1)])
def test_risk_target_uses_filled_entry_and_preserves_the_stop(monkeypatch, regime, multiple):
    from collections import Counter

    trade = SimpleNamespace(
        direction=Direction.SELL, entry_price=100.0, sl_price=105.0, tp_price=85.0,
        partial_targets=[(97.0, 50.0, "partial_1"), (94.0, 25.0, "partial_2")],
    )
    monkeypatch.setattr(BacktestSimulator, "_open_position", lambda *_: trade)
    simulator = object.__new__(RiskTargetReplay)
    simulator.volatility = {CHECK_START: regime}
    simulator.target_multiples = Counter()

    assert simulator._open_position(None, 1, CHECK_START, None) is trade
    assert trade.sl_price == 105.0
    assert trade.tp_price == 100 - 5 * multiple
    assert trade.target_prices == ([97.0] if multiple == 1 else [97.0, 94.0]) + [trade.tp_price]
    assert simulator.target_multiples[multiple] == 1


def test_gold_entry_filters_use_session_direction_and_signal_time():
    facts = EntryFacts("London", "SELL", "Thursday", 30, "Normal", 0.5, 2)
    assert entry_matches("London sells", facts)
    assert not entry_matches("New York sells", facts)
    assert not entry_matches("First 30 minutes", facts)
    assert entry_matches("30 minutes or later", facts)
    assert entry_matches("Low or normal volatility", facts)
    assert entry_matches("Candle body at least 50%", facts)
    assert not entry_matches("Skip Thursday", facts)


@pytest.mark.parametrize(
    "omitted,expected",
    [
        ((), [True, True, True, True, True]),
        (("Monday",), [False, True, True, True, True]),
        (("Thursday",), [True, True, True, False, True]),
        (("Monday", "Thursday"), [False, True, True, False, True]),
    ],
)
def test_gold_weekday_omissions_use_the_johannesburg_signal_date(omitted, expected):
    # This UTC Sunday close falls on Monday in Johannesburg.
    monday = pd.Timestamp("2026-01-04T22:05:00Z")
    closes = [monday + timedelta(days=day) for day in range(5)]
    facts = EntryFacts("London", "SELL", "unused", 30, "Normal", 0.6, 2)
    signal = Signal(direction=Direction.SELL, target_r_multiple=1.0, stop_distance=5.0)
    original = SimpleNamespace(on_bar=lambda _: signal)
    replay = CalendarReplay(
        original, Trial("Directional reclaim", target_r=0.75),
        dict.fromkeys(closes, facts), {}, {}, 5.2, omit_weekdays=omitted,
    )

    outputs = [replay.on_bar(SimpleNamespace(current_time=stamp)) for stamp in closes]

    assert [output is not None for output in outputs] == expected
    assert all(output.stop_distance == 5.0 and output.target_r_multiple == 0.75 for output in outputs if output)
    assert signal.target_r_multiple == 1.0


def test_gold_weekday_study_has_matching_controls_for_each_exit_rule():
    trials = weekday_trials()
    assert len(trials) == 8
    expected = {(), ("Monday",), ("Thursday",), ("Monday", "Thursday")}
    assert {trial.omit_weekdays for trial in trials if trial.minutes is None} == expected
    assert {trial.omit_weekdays for trial in trials if trial.minutes == 60} == expected


def test_gold_stop_and_target_replay_preserves_the_entry_and_invalidation():
    facts = EntryFacts("London", "SELL", "Thursday", 20, "Normal", 0.6, 2)
    signal = Signal(direction=Direction.SELL, sl_mode="structural", tp_mode="risk_multiple",
                    structural_stop_price=105.0, target_r_multiple=1.0, close_exit_level=104.0)
    original = SimpleNamespace(on_bar=lambda _: signal)
    context = SimpleNamespace(current_time=CHECK_START)
    replay = EntryAndExitReplay(
        original, Trial("Directional reclaim", "London sells", "3× today's M5 ACS", 1.5),
        {CHECK_START: facts}, {CHECK_START: 2.0}, {}, 5.2,
    )

    updated = replay.on_bar(context)

    assert updated.direction == signal.direction
    assert updated.sl_mode == "volatility_scaled"
    assert updated.stop_distance == 6.0
    assert updated.target_r_multiple == 1.5
    assert updated.close_exit_level == 104.0
    assert signal.sl_mode == "structural"


def test_gold_training_rank_prefers_consistency_and_adequate_samples():
    full = {"expectancyR": 0.5, "maxDrawdownPercent": 10}
    stable = {"early": {"trades": 30, "expectancyR": 0.1}, "year2025": {"trades": 30, "expectancyR": 0.2}, "full": full}
    unstable = {**stable, "early": {"trades": 30, "expectancyR": -0.1}}
    thin = {**stable, "early": {"trades": 29, "expectancyR": 1.0}}

    assert train_rank(stable) > train_rank(unstable)
    assert train_rank(stable) > train_rank(thin)


@pytest.mark.parametrize(
    "minute,opening,high,low,closing,reason,price,exit_minute",
    [
        (25, 100, 104, 99, 103, "time_exit", 103, 30),
        (25, 100, 104, 94, 103, "stop_loss", 95, 30),
        (40, 101, 115, 94, 103, "time_exit", 101, 40),
        (40, 94, 115, 93, 103, "stop_loss_gap", 94, 40),
    ],
)
def test_gold_elapsed_timer_honors_existing_brackets_and_executes_at_gap_open(
    minute, opening, high, low, closing, reason, price, exit_minute,
):
    candles = pd.DataFrame({
        "time": pd.date_range(CHECK_START, periods=3, freq="5min"),
        "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.0,
    })
    strategy = SimpleNamespace(timeframe="M5", symbols=["XAUUSD"])
    config = BacktestConfig(
        pip_size=1, pip_value_per_lot=1, spread_pips=0, slippage_pips=0, commission_per_lot_per_side=0,
        exit_mode="strategy", apply_live_risk_rules=False,
    )
    simulator = TimedExitSimulator(candles, strategy, 1000, 1, "XAUUSD", config, minutes=30)
    signal = Signal(
        direction=Direction.BUY, sl_mode="fixed", stop_distance=5,
        tp_mode="risk_multiple", target_r_multiple=2,
    )
    entry_bar = SimpleNamespace(time=pd.Timestamp(CHECK_START), open=100.0)
    trade = simulator._open_position(signal, 1.0, CHECK_START, entry_bar)
    assert trade is not None

    simulator._process_exits(trade, SimpleNamespace(
        time=pd.Timestamp(CHECK_START + timedelta(minutes=minute)),
        open=opening, high=high, low=low, close=closing,
    ))

    closed, = simulator.closed_trades
    assert closed.exit_reason == reason
    assert closed.exit_price == price
    assert closed.exit_time == CHECK_START + timedelta(minutes=exit_minute)


def test_gold_minute_path_omits_the_trigger_minute_when_its_high_could_be_later():
    trade = SimpleNamespace(
        entry_time=CHECK_START, exit_time=CHECK_START + timedelta(minutes=5), exit_reason="stop_loss",
        direction=Direction.BUY, entry_mid_price=100, sl_price=95, tp_price=110, risk_cash=5, size_lots=1,
        exit_fills=[],
    )
    config = BacktestConfig(
        pip_size=1, pip_value_per_lot=1, spread_pips=1, slippage_pips=0, commission_per_lot_per_side=0,
    )
    candles = pd.DataFrame({"high": [100.5, 103, 102], "low": [99, 94, 96], "close": [99.5, 101, 101]})
    start = int(CHECK_START.timestamp())

    observed = minute_path(trade, [start, start + 60, start + 120], candles, config)

    assert observed["pathComplete"]
    assert observed["minutesObserved"] == 1
    assert observed["firstCloseAdverse"]
    assert not observed["everNetGreen"]


def test_gold_asia_bracket_variants_preserve_the_saved_signal_and_set_a_single_r_target():
    facts = EntryFacts("London", "BUY", "Thursday", 30, "Normal", 0.6, 2)
    signal = Signal(
        direction=Direction.BUY, sl_mode="fixed", stop_distance=10, average_candle_size=2,
        tp_mode="structural", structural_target_price=110, target_candidates=[105, 110],
        partial_exit_percentages=(50, 0), use_r_fallback=True, break_even_rule="after_partial",
        close_exit_level=93,
    )
    data = SimpleNamespace(
        profiles={"Sweep reclaim": SimpleNamespace(on_bar=lambda _: signal)},
        facts={"Sweep reclaim": {CHECK_START: facts}},
        fixed_stop=5, daily_ranges={}, weekly_ranges={},
    )
    context = SimpleNamespace(current_time=CHECK_START)
    assert AsiaStudyReplay(data, BASELINE, Rule("Reference")).on_bar(context) is signal
    assert AsiaStudyReplay(data, BASELINE, Rule("Skip Thursday", omit_weekdays=("Thursday",))).on_bar(context) is None

    trial = AsiaTrial("Sweep reclaim", stop="2× recent M5 ACS", target_r=0.75)
    updated = AsiaStudyReplay(data, trial, Rule("Reference")).on_bar(context)

    assert updated.stop_distance == 4
    assert updated.tp_mode == "risk_multiple"
    assert updated.target_r_multiple == 0.75
    assert updated.target_candidates == []
    assert updated.partial_exit_percentages is None
    assert updated.close_exit_level == 93
    assert signal.target_candidates == [105, 110]


def test_asia_weekday_rules_test_each_weak_day_and_both_under_each_exit_setting():
    groups = {"weekday": [
        {"condition": "Monday", "expectancyR": -0.3, "2026": {"trades": 8, "expectancyR": 0.1}},
        {"condition": "Thursday", "expectancyR": -0.1, "2026": {"trades": 9, "expectancyR": -0.4}},
    ]}
    rules = weekday_rules(groups)
    expected = {("Monday",), ("Thursday",), ("Monday", "Thursday")}
    assert len(rules) == 6
    assert {rule.omit_weekdays for rule in rules if rule.minutes is None} == expected
    assert {rule.omit_weekdays for rule in rules if rule.minutes == 60} == expected


def test_asia_sensitivity_changes_one_setting_on_the_ranked_setup_at_a_time():
    selected = AsiaTrial("Second candle", "First 30 minutes", "2× recent M5 ACS", 1.5)
    neighbors = sensitivity_trials(selected)
    assert len(neighbors) == 6
    assert {trial.entry for trial in neighbors} == {"First 25 minutes", "First 30 minutes", "First 35 minutes"}
    assert {trial.stop_scale for trial in neighbors} == {0.875, 1.0, 1.125}
    assert {trial.target_r for trial in neighbors} == {1.4, 1.5, 1.6}
    assert all(sum(a != b for a, b in zip(vars(selected).values(), vars(trial).values())) == 1 for trial in neighbors)


def test_gold_liquidation_mark_accounts_for_partial_fills_already_executed():
    fill_time = CHECK_START + timedelta(minutes=15)
    trade = SimpleNamespace(
        direction=Direction.BUY, entry_mid_price=100, size_lots=2, risk_cash=10,
        exit_time=CHECK_START + timedelta(minutes=60),
        exit_fills=[SimpleNamespace(time=fill_time, size_lots=1, pnl=4)],
    )
    config = BacktestConfig(
        pip_size=1, pip_value_per_lot=1, spread_pips=0, slippage_pips=0, commission_per_lot_per_side=0,
    )
    assert liquidation_r(trade, 98, config, CHECK_START) == -0.4
    assert liquidation_r(trade, 98, config, fill_time) == 0.2
