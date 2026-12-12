"""2GS profiles use the shared replay without altering their legacy counterparts."""

from collections import deque
from datetime import timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from broker.instrument_specs import get_instrument_spec
from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, BacktestSimulator
from strategies import asia_breakout, asia_fade, grabber, grids, intra_range, oes, orb, power_ranger
from strategies.five_thirteen import evaluate_2gs as evaluate_513
from strategies import the_ride, the_rubber_band, two_gs_pivot_retest
from strategies.registry import TWO_GS_STRATEGIES, build_strategy, default_variant_for, variants_for
from strategies.parameters import clean_parameters, settings_for
from strategies.two_gs_asia import opening_groups


def bars(rows):
    time = pd.Timestamp("2026-01-06 14:30Z")
    return deque(
        SimpleNamespace(
            time=time + index * timedelta(minutes=5), open=o, high=h, low=l, close=c,
            acs=1.0, eq=95.0, pivot=104.0, pdh=110.0, pdl=84.0, r1=106.0,
            r2=110.0, s1=87.0, s2=82.0, adr=20.0,
            _asdict=lambda o=o, h=h, l=l, c=c: {"open": o, "high": h, "low": l, "close": c},
        )
        for index, (o, h, l, c) in enumerate(rows)
    )


def test_grabber_retests_the_asia_boundary_then_holds_above_eq():
    candles = bars([
        (91, 92, 90.1, 91), (91, 93, 89, 92), (92, 96.4, 91.8, 96),
        (96, 96.5, 95.1, 95.8), (95.8, 96.7, 95.2, 96.5),
    ])
    signal = grabber.evaluate_2gs(
        candles, 90, 100, -1, None, {-1}, get_instrument_spec("US30"), "standard", {},
    )
    assert signal.direction is Direction.BUY
    assert signal.close_exit_level == 90
    assert signal.targets_ahead_of(96.5, 66.5) == [100, 104, 106, 110]


def test_asia_fade_requires_a_body_close_back_inside():
    candles = bars([(92, 93, 91, 92), (92, 93, 89, 91)])
    spec = get_instrument_spec("US30")
    signal = asia_fade.evaluate_2gs(candles, 90, 100, -1, None, {-1}, spec, "sweep_reclaim", {})
    assert signal.direction is Direction.BUY
    assert signal.target_candidates == [95, 100]
    candles[-1].close = 89.5
    assert asia_fade.evaluate_2gs(candles, 90, 100, -1, None, {-1}, spec, "sweep_reclaim", {}) is None


def test_asia_breakout_uses_first_volume_close_and_sets_the_invalidation():
    candles = bars([(99, 100, 98.7, 99.4), (99.4, 102, 99.2, 101.8)])
    spec = get_instrument_spec("US30")
    signal = asia_breakout.evaluate_2gs(
        candles, 90, 100, 1, candles[-1].time, {1}, spec, "close_and_volume", {},
    )
    assert signal.direction is Direction.BUY
    assert signal.close_exit_level == 100
    assert signal.structural_target_price == 106
    assert asia_breakout.evaluate_2gs(
        candles, 90, 100, -1, candles[-1].time, {-1, 1}, spec, "close_and_volume", {},
    ) is None


def test_ranger_retests_on_the_next_bar_and_uses_three_r():
    candles = bars([(90, 99, 88, 95), (95, 105, 94, 104), (102, 108, 99.9, 107)])
    signal = power_ranger.evaluate_2gs(
        candles, 70, 100, 1, candles[1].time, {1},
        get_instrument_spec("NAS100"), "retest", {},
    )
    assert signal.direction is Direction.BUY
    assert signal.close_exit_level == 100
    assert (signal.tp_mode, signal.target_r_multiple, signal.break_even_rule) == ("risk_multiple", 3, "half_target")


def test_first_five_fade_targets_one_r_in_the_opposite_direction():
    candles = bars([(95, 100, 90, 95), (95, 102, 94, 99)])
    signal = oes.evaluate_2gs(
        candles, 90, 100, 1, None, {1}, get_instrument_spec("XAUUSD"), "touch", {},
    )
    assert signal.direction is Direction.SELL
    assert (signal.tp_mode, signal.target_r_multiple) == ("risk_multiple", 1)


def test_intra_range_asks_for_a_rejection_after_the_fakeout():
    candles = bars([(101, 103, 99.4, 102), (102, 102.1, 100.1, 101.3)])
    spec = get_instrument_spec("US30")
    signal = intra_range.evaluate_2gs(candles, 100, 220, -1, None, {-1}, spec, "next_candle_rejection", {})
    assert signal.direction is Direction.BUY
    assert signal.structural_target_price == 220
    assert intra_range.evaluate_2gs(candles, 100, 180, -1, None, {-1}, spec, "next_candle_rejection", {}) is None


def test_opening_range_requires_three_completed_five_minute_candles():
    frame = pd.DataFrame({
        "new_york_minutes": [0, 5, 10, 15],
        "asia_day": [pd.Timestamp("2026-01-06")] * 4,
        "new_york": [True] * 4, "high": [101, 102, 103, 107], "low": [98, 97, 99, 101],
    })
    later, low, high, session, opening = next(
        opening_groups(frame, "two_gs_power_ranger", 5, False, {})
    )
    assert (low, high, session) == (97, 103, "New York")
    assert opening[0].new_york_minutes == 10
    assert later["new_york_minutes"].tolist() == [15]


def test_grid_enters_after_two_held_closes_and_targets_next_grid():
    candles = bars([(2400.6, 2401, 2399.8, 2400.8), (2400.8, 2401.2, 2400.3, 2401)])
    spec = get_instrument_spec("XAUUSD")
    signal = grids.evaluate_2gs(candles, 0, 0, 0, None, set(), spec, "grid_hold", {})
    assert signal.direction is Direction.BUY
    assert signal.structural_stop_price == pytest.approx(2397.3)
    assert signal.structural_target_price == 2405


def test_supertrend_prefix_is_unchanged_by_future_candles():
    candles = pd.DataFrame({
        "high": [101, 102, 105, 111, 89], "low": [99, 100, 101, 104, 84], "close": [100, 101, 104, 110, 88],
    })
    expected = orb.supertrend(candles.iloc[:4], 3, 1.6)
    pd.testing.assert_series_equal(orb.supertrend(candles, 3, 1.6).iloc[:4], expected)
    assert expected.iloc[2] == pytest.approx(102 + 1.6 * (2 + 2 + 4) / 3 + 1)


def test_open_target_uses_half_risk_and_trailing_stop_only_after_close():
    from api import ProgressStrategy

    class Trail:
        name = "trail"
        timeframe = "M5"
        symbols = ["US30"]

        def on_bar(self, context):
            if len(context.df) == 1:
                return Signal(direction=Direction.BUY, sl_mode="fixed", stop_distance=10,
                              tp_mode="open", risk_multiplier=0.5)
            return None

        def trailing_stop(self, timestamp, direction):
            return 105

    candles = pd.DataFrame(
        [(100, 102, 99, 100), (100, 112, 99, 110), (110, 112, 103, 107)],
        columns=["open", "high", "low", "close"],
    )
    candles["time"] = pd.date_range("2026-01-06 14:30", periods=len(candles), freq="5min", tz="UTC")
    result = BacktestSimulator(
        candles, ProgressStrategy(Trail(), len(candles), {}), starting_balance=10_000, risk_percent=1, symbol="US30",
        config=BacktestConfig(
            exit_mode="strategy", atr_period=1, pip_size=1, pip_value_per_lot=1,
            spread_pips=0, slippage_pips=0, commission_per_lot_per_side=0, apply_live_risk_rules=False,
        ),
    ).run()
    trade, = result.trades
    assert trade.tp_price is None
    assert trade.risk_cash == 50
    assert trade.exit_price == 105
    assert trade.exit_reason == "trailing_stop"


def test_513_uses_the_daily_candle_and_a_shared_adr_stop():
    candles = bars([(93, 94, 91, 92), (92, 93, 89, 91)])
    candles[-1].daily_open = 94
    candles[-1].previous_open = 90
    candles[-1].previous_close = 95
    candles[-1].poc = 93
    signal = evaluate_513(candles, 90, 100, -1, None, {-1}, get_instrument_spec("US30"), "adr_target", {})
    assert signal.direction is Direction.BUY
    assert (signal.sl_mode, signal.stop_distance, signal.tp_mode, signal.target_distance) == ("adr", 25, "adr", 15)
    assert signal.scale_in_fractions == (0.25, 0.5)
    assert evaluate_513(candles, 90, 100, -1, None, {-1, 1}, get_instrument_spec("US30"), "adr_target", {}) is None


def test_scale_ins_share_one_stop_one_trade_and_equal_lot_sizes():
    class Ladder:
        timeframe = "M5"

        def on_bar(self, context):
            if len(context.df) == 1:
                return Signal(direction=Direction.BUY, sl_mode="fixed", stop_distance=20,
                              tp_mode="fixed", target_distance=10, scale_in_fractions=(0.25, 0.5))
            return None

    candles = pd.DataFrame(
        [(100, 102, 99, 100), (100, 102, 94, 94), (94, 96, 88, 89),
         (89, 91, 81, 88), (88, 89, 78, 79)],
        columns=["open", "high", "low", "close"],
    )
    candles["time"] = pd.date_range("2026-01-06 14:30", periods=len(candles), freq="5min", tz="UTC")
    result = BacktestSimulator(
        candles, Ladder(), starting_balance=10_000, risk_percent=1, symbol="US30",
        config=BacktestConfig(
            exit_mode="strategy", atr_period=1, pip_size=1, pip_value_per_lot=1,
            spread_pips=0, slippage_pips=0, commission_per_lot_per_side=0, apply_live_risk_rules=False,
        ),
    ).run()
    trade, = result.trades
    assert [price for _, price, _ in trade.entry_fills] == [100, 94, 89]
    assert [lots for _, _, lots in trade.entry_fills] == [1.66] * 3
    assert trade.sl_price == trade.exit_price == 80
    assert -trade.pnl == pytest.approx(trade.risk_cash)
    assert trade.risk_cash <= 100


def playbook_rows(rows):
    times = pd.date_range("2026-01-06 14:30", periods=len(rows), freq="5min", tz="UTC")
    data = pd.DataFrame(rows, columns=["open", "high", "low", "close", "ema", "vwap"])
    data["time"], data["closed_at"] = times, times + pd.Timedelta(minutes=5)
    data["session_minute"], data["session_day"] = range(0, len(rows) * 5, 5), times.normalize()
    data["acs"], data["adr"], data["pivot"] = 1.0, 24.0, 100.0
    data["entry_allowed"], data["playbook_chop"], data["far"] = True, False, False
    data["pdh"], data["pre_high"], data["session_high"] = 130.0, 120.0, 110.0
    data["trend"] = 1
    data["ema_slope"], data["vwap_slope"] = data["ema"].diff(), data["vwap"].diff()
    return data


def test_ride_signals_on_the_first_ema_hold_close_and_exits_on_a_later_close(monkeypatch):
    data = playbook_rows([
        (99, 103, 98, 102, 100, 98),
        (102, 104, 100.9, 103, 101, 99),
        (103, 105, 101.9, 104, 102, 100),
        (104, 104.5, 101, 101.5, 102.5, 101),
    ])
    monkeypatch.setattr(the_ride, "playbook_inputs", lambda *args: (data, []))
    replay = the_ride.prepare_replay(data, "M5", "US30", {"ride_first_minute": 0}, events=[])
    assert list(replay.signals) == [data["closed_at"].iat[1]]
    entry = replay.signals[data["closed_at"].iat[1]]
    assert entry.direction is Direction.BUY
    assert entry.tp_mode == "open"
    assert replay.ema_exits[data["closed_at"].iat[3]] is Direction.BUY


def test_rubber_band_checks_the_strong_trend_switch_and_targets_vwap(monkeypatch):
    data = playbook_rows([
        (99, 100, 98, 99, 99, 100),
        (99, 99.5, 97.5, 98, 98, 100),
        (98, 98.5, 96.5, 97, 97, 100),
        (97, 97.5, 92.5, 93, 94, 100),
        (93, 97.2, 92.8, 97, 95, 100),
    ])
    data["trend"] = -1
    data.loc[3, "far"] = True
    monkeypatch.setattr(the_rubber_band, "playbook_inputs", lambda *args: (data, []))
    skipped = the_rubber_band.prepare_replay(data, "M5", "US30", {"rb_grind_bars": 2}, events=[])
    assert not skipped.signals
    replay = the_rubber_band.prepare_replay(
        data, "M5", "US30", {"rb_allow_trend_day": True, "rb_grind_bars": 2}, events=[],
    )
    entry, = replay.signals.values()
    assert entry.direction is Direction.BUY
    assert entry.structural_target_price == 100
    assert entry.risk_multiplier == 0.5


@pytest.mark.parametrize("date, rank, advance, first_level, overrides, expected", [
    (20, 0.75, True, True, {}, True),
    (20, 0.95, True, True, {}, False),
    (21, 0.85, True, True, {}, False),
    (20, 0.85, False, True, {}, False),
    (20, 0.85, True, False, {}, False),
    (21, 0.95, True, True, {"pivot_last_entry_day": 31, "pivot_high_volatility_only": False}, True),
])
def test_gold_pivot_confirmed_variant_filters_closed_signals_and_keeps_legacy(
    monkeypatch, date, rank, advance, first_level, overrides, expected,
):
    module = two_gs_pivot_retest
    candles = pd.DataFrame([
        (99.0, 100.0, 98.5, 99.0),
        (99.0, 101.5, 98.9, 101.0),
        (101.0, 101.1, 99.95, 100.4),
        (100.4, 101.2, 100.15, 100.9 if advance else 100.3),
    ], columns=["open", "high", "low", "close"])
    candles["time"] = pd.date_range(f"2026-01-{date} 08:00Z", periods=len(candles), freq="5min")
    data = candles.assign(
        closed_at=candles["time"] + pd.Timedelta(minutes=5), broker_day=candles["time"].dt.normalize(),
        session_minute=[0, 5, 10, 15], entry_allowed=[False, False, False, True],
        acs=1.0, adr=10.0, pivot=93.0, pdh=110.0, pdl=85.0, vwap=99.0,
    )
    levels = pd.DataFrame({
        "R1": 100.0 if first_level else 95.0, "R2": 105.0 if first_level else 100.0,
        "R3": 110.0, "R4": 115.0, "S1": 94.0, "S2": 90.0, "S3": 85.0,
    }, index=data.index)
    monkeypatch.setattr(module, "playbook_inputs", lambda *args: (data.copy(), []))
    monkeypatch.setattr(module, "prepared_levels", lambda *args: levels)
    monkeypatch.setattr(module, "candle_range_rank", lambda frame: pd.Series(rank, index=frame.index))

    strategy_id = "two_gs_pivot_retest"
    assert module.CONFIRMED_FIRST_PIVOT in variants_for(strategy_id)
    assert default_variant_for(strategy_id) == "daily_break_and_retest"
    original = build_strategy(strategy_id, "M5", symbol="XAUUSD")
    original.prepare(candles)
    old_signal, = original.replay.signals.values()
    assert old_signal.tp_mode == "structural"
    assert old_signal.structural_target_price == (105.0 if first_level else 110.0)

    confirmed = build_strategy(strategy_id, "M5", module.CONFIRMED_FIRST_PIVOT, "XAUUSD")
    confirmed.parameters = clean_parameters(strategy_id, overrides)
    confirmed.prepare(candles)
    if not expected:
        assert not confirmed.replay.signals
        return

    stamp, = confirmed.replay.signals
    signal = confirmed.replay.signals[stamp]
    assert stamp == data["closed_at"].iat[-1]
    assert signal.close_exit_level == 100
    assert signal.sl_mode == "volatility_scaled"
    assert signal.stop_distance == pytest.approx(3 * (candles["high"] - candles["low"]).mean())
    assert signal.tp_mode == "risk_multiple"
    assert signal.target_r_multiple == 2.0
    assert signal.target_distance == pytest.approx(2 * signal.stop_distance)


def test_gold_pivot_volatility_rank_matches_the_observed_history_and_ignores_future_bars():
    data = pd.DataFrame({"high": [101, 102, 101, 103, 105] * 120, "low": 100.0})
    full = two_gs_pivot_retest.candle_range_rank(data)
    prefix = two_gs_pivot_retest.candle_range_rank(data.iloc[:525])
    pd.testing.assert_series_equal(full.iloc[:525], prefix)
    assert pd.isna(full.iat[48])

    means = (data["high"] - data["low"]).rolling(20, min_periods=1).mean().iloc[25:525]
    current = means.iat[-1]
    expected = (means.lt(current).sum() + 0.5 * means.eq(current).sum()) / len(means)
    assert full.iat[524] == pytest.approx(expected)


@pytest.mark.parametrize("strategy_id", sorted(TWO_GS_STRATEGIES))
def test_each_available_2gs_entry_builds_for_its_designed_market(strategy_id):
    instrument = TWO_GS_STRATEGIES[strategy_id][0]
    strategy = build_strategy(strategy_id, "M5", symbol=instrument)
    assert strategy.name == strategy_id
    assert callable(strategy.prepare)
    timestamps = pd.date_range("2026-01-05 00:00", periods=500, freq="5min", tz="UTC")
    candles = pd.DataFrame({
        "time": timestamps, "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.3, "volume": 50,
    })
    strategy.parameters = {"news_events": False}
    strategy.prepare(candles)
    assert isinstance(strategy.replay.signals, dict)
    assert any(setting["key"] == "max_session_loss_R" for setting in settings_for(strategy_id))

