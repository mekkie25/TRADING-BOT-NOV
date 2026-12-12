"""New dossier-only tests for the Grabber strategy.

These tests do not touch the existing Grabber test class. They verify only the
dossier entry-model path (entry_model == "dossier") using the known-good dossier
input from the task spec.
"""

from datetime import datetime, timezone

import pytest
import pandas as pd

from broker.instrument_specs import get_instrument_spec
from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, BacktestSimulator
from knowledge.asia_levels import AsiaLevelsReport
from knowledge.daily_flip import DailyFlipReport
from knowledge.strategy_sessions import StrategySession
from knowledge.volume_profile import VolumeProfileReport
from strategies.context import MarketFacts, PreviousDayFacts
from strategies.grabber import evaluate


def _daily_flip_report() -> "DailyFlipReport":
    return DailyFlipReport(
        day=_current_time().date(),
        level=None,
        source_candle_time=None,
        summary="No Daily Flip level: no current-day candle was available.",
    )


def _previous_day_facts(
    pd_high=None,
    pd_low=None,
    pd_close=None,
    pd_equilibrium=None,
    pd_pivots=None,
) -> PreviousDayFacts:
    return PreviousDayFacts(
        high=pd_high,
        low=pd_low,
        close=pd_close,
        equilibrium=pd_equilibrium,
        pivots=pd_pivots if pd_pivots is not None else {},
    )


def _dossier_facts(
    acs: float = 2.0,
    previous_day: PreviousDayFacts | None = None,
) -> MarketFacts:
    now = datetime(2025, 1, 2, 8, 15, tzinfo=timezone.utc)
    return MarketFacts(
        current_time=now,
        timeframe="M5",
        session=StrategySession(
            name="London",
            observed_at_utc=now,
            local_time=now,
            is_open_window=True,
        ),
        average_candle_size=acs,
        asia=AsiaLevelsReport(
            observed_at_utc=now,
            session_date="2025-01-02",
            high=100.0,
            low=90.0,
            candle_count=12,
            level_mode="wick",
            session_complete=True,
            summary="Asia high and low available",
        ),
        previous_day=previous_day or _previous_day_facts(),
        daily_flip=_daily_flip_report(),
        ema_200=None,
        volume_profile=VolumeProfileReport(
            poc=None,
            vah=None,
            val=None,
            bin_size=None,
            value_area_fraction=None,
            source=None,
            approximate=False,
            candle_count=0,
            summary="No volume profile available",
        ),
    )


def _daily_flip_report() -> "DailyFlipReport":
    return DailyFlipReport(
        day=_current_time().date(),
        level=None,
        source_candle_time=None,
        summary="No Daily Flip level: no current-day candle was available.",
    )


def _current_time() -> datetime:
    return datetime(2025, 1, 2, 8, 15, tzinfo=timezone.utc)


def _session() -> StrategySession:
    now = _current_time()
    return StrategySession(
        name="London",
        observed_at_utc=now,
        local_time=now,
        is_open_window=True,
    )


def _asia() -> AsiaLevelsReport:
    now = _current_time()
    return AsiaLevelsReport(
        observed_at_utc=now,
        session_date="2025-01-02",
        high=100.0,
        low=90.0,
        candle_count=12,
        level_mode="wick",
        session_complete=True,
        summary="Asia high and low available",
    )


def _dossier_facts_full(
    acs: float = 2.0,
    previous_day: PreviousDayFacts | None = None,
    daily_flip=None,
) -> MarketFacts:
    if daily_flip is None:
        daily_flip = _daily_flip_report()
    now = _current_time()
    return MarketFacts(
        current_time=now,
        timeframe="M5",
        session=_session(),
        average_candle_size=acs,
        asia=_asia(),
        previous_day=previous_day or _previous_day_facts(),
        daily_flip=daily_flip,
        ema_200=None,
        volume_profile=VolumeProfileReport(
            poc=None,
            vah=None,
            val=None,
            bin_size=None,
            value_area_fraction=None,
            source=None,
            approximate=False,
            candle_count=0,
            summary="No volume profile available",
        ),
    )


def _dossier_candles() -> pd.DataFrame:
    now = datetime(2025, 1, 2, 8, 15, tzinfo=timezone.utc)
    return pd.DataFrame(
        [
            {"time": now, "open": 91.0, "high": 92.0, "low": 89.0, "close": 91.0},
            {"time": now, "open": 91.0, "high": 95.8, "low": 91.0, "close": 95.5},
            {"time": now, "open": 95.5, "high": 96.5, "low": 94.8, "close": 96.0},
        ]
    )


class TestGrabberDossierMode:
    """Tests for the Grabber dossier entry-model defaults."""

    def _signal(self, **overrides: object) -> Direction | None:
        spec = get_instrument_spec("XAUUSD")
        settings: dict = {"entry_model": "dossier"}
        settings.update({k: v for k, v in overrides.items() if v is not None})
        facts = _dossier_facts_full(previous_day=_previous_day_facts(
            pd_equilibrium=95.0,
        ))
        candles = _dossier_candles()
        signal = evaluate(candles, facts, spec, parameters=settings, variant="standard")
        if signal is None:
            return None
        # The test helpers below care about direction; return the signal object elsewhere.
        return signal

    def test_default_dossier_stop_is_fixed_30_pips_on_xauusd(self) -> None:
        spec = get_instrument_spec("XAUUSD")
        facts = _dossier_facts_full(previous_day=_previous_day_facts(
            pd_equilibrium=95.0,
        ))
        candles = _dossier_candles()
        signal = evaluate(
            candles,
            facts,
            spec,
            parameters={"entry_model": "dossier"},
            variant="standard",
        )
        assert signal is not None
        assert signal.sl_mode == "fixed"
        expected_stop_distance = spec.price_distance(30.0, "pips")
        assert signal.stop_distance == pytest.approx(expected_stop_distance)

    def test_dossier_stop_structural_gives_structural_sl_mode(self) -> None:
        spec = get_instrument_spec("XAUUSD")
        facts = _dossier_facts_full(previous_day=_previous_day_facts(
            pd_equilibrium=95.0,
        ))
        candles = _dossier_candles()
        signal = evaluate(
            candles,
            facts,
            spec,
            parameters={"entry_model": "dossier", "dossier_stop": "structural"},
            variant="standard",
        )
        assert signal is not None
        assert signal.sl_mode == "structural"

    def test_stop_preset_gold_40_gives_a_40_pip_stop(self) -> None:
        spec = get_instrument_spec("XAUUSD")
        facts = _dossier_facts_full(previous_day=_previous_day_facts(
            pd_equilibrium=95.0,
        ))
        candles = _dossier_candles()
        signal = evaluate(
            candles,
            facts,
            spec,
            parameters={"entry_model": "dossier", "stop_preset": "gold_40"},
            variant="standard",
        )
        assert signal is not None
        assert signal.sl_mode == "fixed"
        expected_stop_distance = spec.price_distance(40.0, "pips")
        assert signal.stop_distance == pytest.approx(expected_stop_distance)

    def test_long_above_eq_lists_only_targets_ahead_nearest_first(self) -> None:
        facts = _dossier_facts(
            previous_day=_previous_day_facts(
                pd_high=105.0,
                pd_low=85.0,
                pd_close=None,
                pd_equilibrium=95.0,
                pd_pivots={"P": 97.0, "R1": 107.0, "S1": 87.0},
            ),
        )
        candles = _dossier_candles()
        signal = evaluate(
            candles, facts, get_instrument_spec("XAUUSD"),
            parameters={"entry_model": "dossier"}, variant="standard",
        )

        assert signal is not None
        assert signal.direction == Direction.BUY
        entry = float(candles.iloc[-1]["close"])
        assert entry > 95.0
        targets = signal.targets_ahead_of(entry, entry - signal.stop_distance)
        assert targets == [97.0, 100.0, 105.0, 107.0]
        assert 95.0 not in targets
        assert signal.structural_target_price == 97.0
        assert signal.definition_parameters["eq_retrace_exit"] is False

        # A gap above all candidate levels uses risk at the actual fill.
        assert signal.targets_ahead_of(110.0, 108.0) == [112.0, 114.0, 116.0]


def _simulate_grabber_exits(bars, break_even_rule="none", direction=Direction.BUY, **signal_options):
    signal = Signal(
        direction=direction,
        strategy_name="grabber",
        sl_mode="fixed",
        stop_distance=10,
        tp_mode="structural",
        target_candidates=[80 if direction == Direction.BUY else 120],
        fallback_target_r_multiples=[1, 2, 3],
        partial_exit_percentages=(50, 25),
        break_even_rule=break_even_rule,
        **signal_options,
    )

    class OneSignal:
        timeframe = "M5"

        def on_bar(self, context):
            return signal if len(context.df) == 1 else None

    candles = pd.DataFrame(bars, columns=["open", "high", "low", "close"])
    candles["time"] = pd.date_range("2025-01-02 14:30", periods=len(bars), freq="5min", tz="UTC")
    return BacktestSimulator(
        candles, OneSignal(), starting_balance=10_000, risk_percent=1,
        symbol="US30",
        config=BacktestConfig(
            exit_mode="strategy", atr_period=1, pip_size=1, pip_value_per_lot=1,
            spread_pips=0, commission_per_lot_per_side=0, apply_live_risk_rules=False,
        ),
    ).run()


def test_grabber_partials_fill_at_1r_2r_and_runner_at_3r():
    result = _simulate_grabber_exits([
        (100, 101, 99, 100), (100, 111, 99, 109),
        (109, 121, 106, 119), (119, 131, 118, 130),
    ])
    trade, = result.trades
    assert [fill.reason for fill in trade.exit_fills] == ["partial_1", "partial_2", "runner"]
    assert [fill.price for fill in trade.exit_fills] == [110, 120, 130]
    assert [fill.size_lots for fill in trade.exit_fills] == [5, 2.5, 2.5]
    assert result.final_balance == 10_175
    assert trade.r_multiple == 1.75


@pytest.mark.parametrize(("direction", "entry_bar", "return_bar", "pivot"), [
    (Direction.BUY, (100, 109, 99, 107), (107, 108, 99, 101), 105),
    (Direction.SELL, (100, 101, 91, 93), (93, 101, 92, 99), 95),
])
def test_grabber_pivot_close_moves_stop_and_records_break_even(direction, entry_bar, return_bar, pivot):
    result = _simulate_grabber_exits(
        [(100, 101, 99, 100), entry_bar, return_bar],
        "close_beyond_pivot", direction, daily_pivot=pivot,
    )
    trade, = result.trades
    exit_fill, = trade.exit_fills
    assert trade.break_even_active
    assert exit_fill.price == trade.entry_price == 100
    assert exit_fill.reason == trade.exit_reason == "break_even_stop"
    assert result.breakeven == 1
    assert result.losses == 0


def test_grabber_existing_stop_wins_when_one_bar_also_touches_break_even_trigger():
    result = _simulate_grabber_exits(
        [(100, 101, 99, 100), (100, 111, 89, 104)], "at_1R",
    )
    trade, = result.trades
    exit_fill, = trade.exit_fills
    assert exit_fill.price == 90
    assert exit_fill.reason == "stop_loss_both_touched"
    assert trade.break_even_active is False


def test_grabber_1r_trigger_arms_stop_after_first_partial():
    result = _simulate_grabber_exits(
        [(100, 101, 99, 100), (100, 111, 99, 104), (104, 105, 99, 101)], "at_1R",
    )
    trade, = result.trades
    assert [(fill.reason, fill.price) for fill in trade.exit_fills] == [
        ("partial_1", 110), ("break_even_stop", 100),
    ]
    assert trade.pnl == 50
def test_grabber_80_percent_trigger_moves_stop_on_one_r_plan():
    signal = Signal(
        direction=Direction.BUY, strategy_name="grabber", sl_mode="fixed", stop_distance=10,
        tp_mode="fixed", target_distance=10, fallback_target_r_multiples=[1, 2, 3],
        partial_exit_percentages=(50, 25), break_even_rule="80pct_of_target",
    )

    class OneSignal:
        timeframe = "M5"

        def on_bar(self, context):
            return signal if len(context.df) == 1 else None

    candles = pd.DataFrame(
        [(100, 101, 99, 100), (100, 108, 99, 107), (107, 107, 99, 101)],
        columns=["open", "high", "low", "close"],
    )
    candles["time"] = pd.date_range("2025-01-02 14:30", periods=3, freq="5min", tz="UTC")
    result = BacktestSimulator(
        candles, OneSignal(), starting_balance=10_000, risk_percent=1,
        symbol="US30",
        config=BacktestConfig(
            exit_mode="strategy", atr_period=1, pip_size=1, pip_value_per_lot=1,
            spread_pips=0, commission_per_lot_per_side=0, apply_live_risk_rules=False,
        ),
    ).run()

    trade, = result.trades
    assert trade.exit_reason == "break_even_stop"
    assert trade.exit_price == 100
    assert result.breakeven == 1
