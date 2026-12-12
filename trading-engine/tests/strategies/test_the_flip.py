from types import SimpleNamespace

import pandas as pd
import pytest

from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, BacktestSimulator
from strategies.registry import build_strategy
from strategies.the_flip import FlipReplay, market_lines, prepare_replay


def sample_candles():
    opens = pd.date_range("2025-01-06 21:55", periods=12, freq="5min", tz="UTC").append(
        pd.date_range("2025-01-07 13:00", periods=34, freq="5min", tz="UTC")
    )
    data = pd.DataFrame({"time": opens, "open": 100.0, "high": 100.2, "low": 99.8, "close": 100.0, "volume": 10})
    pullback = data["time"].between(pd.Timestamp("2025-01-07 14:30Z"), pd.Timestamp("2025-01-07 14:55Z"))
    data.loc[pullback, ["open", "high", "low", "close"]] = [99.8, 100.0, 99.6, 99.8]
    breakout = data["time"].eq(pd.Timestamp("2025-01-07 15:00Z"))
    data.loc[breakout, ["open", "high", "low", "close"]] = [99.8, 103.2, 99.7, 103.0]
    later = data["time"].gt(pd.Timestamp("2025-01-07 15:00Z"))
    data.loc[later, ["open", "high", "low", "close"]] = [101.05, 101.65, 101.03, 101.60]
    return data


def settings(**updates):
    return {"sl_mode": "fixed", "tp_mode": "fixed", **updates}


def test_flip_uses_first_close_and_requires_wider_market_for_four_checks():
    candles = sample_candles()
    entry = pd.Timestamp("2025-01-07 15:05Z")
    replay = prepare_replay(candles, "M5", "US30", settings(), companion=candles, events=[])
    assert list(replay.signals) == [entry]
    assert replay.signals[entry].direction == Direction.BUY
    assert replay.signals[entry].confluence_count == 4
    without_peer = prepare_replay(candles, "M5", "US30", settings(), events=[])
    assert not without_peer.signals
    assert any("NAS100" in note for note in without_peer.assumptions)


@pytest.mark.parametrize(("hold", "expected"), [(0, "15:05"), (15, "15:20"), (30, "15:35")])
def test_flip_hold_variants_only_enter_after_wait(hold, expected):
    candles = sample_candles()
    replay = prepare_replay(
        candles, "M5", "US30", settings(cross_hold_min=hold), companion=candles, events=[],
    )
    assert list(replay.signals) == [pd.Timestamp(f"2025-01-07 {expected}Z")]


def test_flip_wick_and_major_news_block_entry():
    candles = sample_candles()
    breakout = candles["time"].eq(pd.Timestamp("2025-01-07 15:00Z"))
    wick_only = candles.copy()
    wick_only.loc[breakout, "close"] = 99.8
    wick_only.loc[wick_only["time"].gt(pd.Timestamp("2025-01-07 15:00Z")), "open"] = 103.0
    assert not prepare_replay(wick_only, "M5", "US30", settings(), companion=candles, events=[]).signals
    news = SimpleNamespace(
        event_name="CPI", event_time_utc=pd.Timestamp("2025-01-07 13:30Z"), currency="USD", impact="high"
    )
    assert not prepare_replay(candles, "M5", "US30", settings(), companion=candles, events=[news]).signals


def test_cash_open_is_930_new_york_in_both_dst_seasons():
    data = pd.DataFrame({
        "time": pd.to_datetime(["2025-01-07 14:30Z", "2025-07-07 13:30Z"]),
        "open": [100, 100], "high": [101, 101], "low": [99, 99], "close": [100, 100], "volume": [1, 1],
    })
    assert market_lines(data, "M5", "US30", {})["session_minute"].tolist() == [0, 0]


def test_flip_partial_then_ema_close_uses_single_trade_and_arms_break_even():
    strategy = build_strategy("the_flip", "M5", symbol="US30")
    times = pd.date_range("2025-01-07 15:00Z", periods=3, freq="5min")
    candles = pd.DataFrame(
        [(100, 101, 99, 100), (100, 111, 99, 109), (109, 110, 104, 105)],
        columns=["open", "high", "low", "close"],
    )
    candles["time"] = times
    signal = Signal(
        Direction.BUY, strategy_name="the_flip", sl_mode="fixed", tp_mode="fixed",
        stop_distance=10, target_distance=10, partial_exit_percentages=(50, 0),
        break_even_rule="after_partial", trail_after_first_target=True,
    )
    strategy.replay = FlipReplay({times[1]: signal}, {times[-1] + pd.Timedelta(minutes=5): Direction.BUY}, [])
    result = BacktestSimulator(
        candles, strategy, starting_balance=10_000, risk_percent=1, symbol="US30",
        config=BacktestConfig(
            pip_size=1, pip_value_per_lot=1, spread_pips=0, commission_per_lot_per_side=0,
            atr_period=1, exit_mode="strategy", apply_live_risk_rules=False,
        ),
    ).run()
    trade, = result.trades
    assert [(fill.reason, fill.price, fill.size_lots) for fill in trade.exit_fills] == [
        ("partial_1", 110, 5), ("ema_close", 105, 5),
    ]
    assert trade.break_even_active
    assert trade.pnl == 75

