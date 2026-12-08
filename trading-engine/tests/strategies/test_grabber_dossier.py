"""New dossier-only tests for the Grabber strategy.

These tests do not touch the existing Grabber test class. They verify only the
dossier entry-model path (entry_model == "dossier") using the known-good dossier
input from the task spec.
"""

from datetime import datetime, timezone

import pytest
import pandas as pd

from broker.instrument_specs import get_instrument_spec
from engine.models import Direction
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

    def test_ladder_order_targets_asia_high_when_pivot_between_price_and_asia_high(
        self
    ) -> None:
        spec = get_instrument_spec("XAUUSD")
        facts = _dossier_facts(
            previous_day=_previous_day_facts(
                pd_high=None,
                pd_low=None,
                pd_close=None,
                pd_equilibrium=95.0,
                pd_pivots={"P": 97.0},
            ),
        )
        candles = _dossier_candles()
        signal = evaluate(
            candles,
            facts,
            spec,
            parameters={
                "entry_model": "dossier",
                "dossier_target": "ladder_order",
                # Put the daily pivot between current price and the Asia high so
                # the ladder order chooses the Asia high, not the pivot.
            },
            variant="standard",
        )
        # The harness tests reach immediately into the returned Signal to inspect
        # structural targets; ensure the dossier path still produces one.
        assert signal is not None
        assert signal.direction == Direction.BUY
        assert signal.structural_target_price == pytest.approx(100.0)

    def test_dossier_target_nearest_targets_the_pivot_when_it_is_closer_than_asia_high(
        self
    ) -> None:
        spec = get_instrument_spec("XAUUSD")
        facts = _dossier_facts(
            previous_day=_previous_day_facts(
                pd_high=None,
                pd_low=None,
                pd_close=None,
                pd_equilibrium=95.0,
                pd_pivots={"P": 97.0},
            ),
        )
        candles = _dossier_candles()
        signal = evaluate(
            candles,
            facts,
            spec,
            parameters={
                "entry_model": "dossier",
                "dossier_target": "nearest",
            },
            variant="standard",
        )
        assert signal is not None
        assert signal.direction == Direction.BUY
        assert signal.structural_target_price == pytest.approx(97.0)
