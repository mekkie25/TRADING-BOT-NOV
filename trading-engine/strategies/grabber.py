"""Grabber strategy evaluation for the trading bot.

Dossier mode (entry_model == "dossier") changes the stop and target defaults:
- Default stop is a fixed 30 pips (stop_preset / fixed_stop really apply here).
- Target ladder in dossier order: Asia opposite extreme, then daily pivot,
  then EQ, with 1:2 as the fallback.

The "structural beyond the sweep" stop is still selectable via sl_mode when
entry_model is not "dossier" or when the user explicitly overrides.
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

from broker.instrument_specs import InstrumentSpec
from knowledge.operational_definitions import close_back_rejection, wick_rejection
from strategies.confluence import ConfluenceReason, count_confluence
from strategies.context import (
    AsiaLevelsReport,
    DailyFlipReport,
    MarketFacts,
    PreviousDayFacts,
    VolumeProfileReport,
)


class Direction(Enum):
    BUY = 1
    SELL = -1


@dataclass(frozen=True)
class Signal:
    name: str
    variant: str
    direction: Direction
    candles: pd.DataFrame
    facts: MarketFacts
    instrument_spec: InstrumentSpec
    parameters: Dict[str, Any]
    structural_stop_price: Optional[float]
    structural_target_price: Optional[float]
    default_stop: float
    default_target: float
    default_distance_unit: str
    sl_mode: str
    tp_mode: str
    stop_distance: Optional[float] = None
    target_distance: Optional[float] = None
    entry_model: str = ""
    extra_reasons: Tuple[str, ...] = ()


def make_signal(
    *,
    name: str,
    variant: str,
    direction: Direction,
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Dict[str, Any],
    structural_stop_price: Optional[float],
    structural_target_price: Optional[float],
    default_stop: float,
    default_target: float,
    default_distance_unit: str,
    sl_mode: str = "structural",
    tp_mode: str = "structural",
    entry_model: str = "",
    extra_reasons: Tuple[str, ...] = (),
) -> Signal:
    reasons: List[Any] = [ConfluenceReason(name="entry", group="candle_confirmation", present=True)]
    if extra_reasons:
        reasons.extend(ConfluenceReason(name=r, group="other", present=True) for r in extra_reasons)
    return Signal(
        name=name,
        variant=variant,
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=parameters,
        structural_stop_price=structural_stop_price,
        structural_target_price=structural_target_price,
        default_stop=default_stop,
        default_target=default_target,
        default_distance_unit=default_distance_unit,
        sl_mode=sl_mode,
        tp_mode=tp_mode,
        entry_model=entry_model,
        extra_reasons=tuple(extra_reasons),
    )


def evaluate(
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    settings: Dict[str, Any],
    variant: str = "standard",
) -> Optional[Signal]:
    # --- settings ---
    direction_pref = str(settings.get("direction_preference", "both")).lower()
    allowed_sessions = settings.get("allowed_sessions")
    entry_model = str(settings.get("entry_model", "")).lower()
    dossier_mode = entry_model == "dossier"
    duration_candles = int(settings.get("minimum_candles", 20))
    acs = float(settings.get("average_candle_size", 0.0005))
    sweep_minimum = float(settings.get("sweep_minimum_acs", 0.05))
    sweep_maximum = float(settings.get("sweep_maximum_acs", 500.0))
    touch_tol = float(settings.get("sweep_touch_tolerance_pips", 1.0))
    pip_size = instrument_spec.pip_size or 0.0001

    # session filter
    if allowed_sessions is not None and facts.session is not None:
        if facts.session.name not in allowed_sessions:
            return None

    # --- Asia low/high ---
    asia_high = facts.asia.high if facts.asia is not None else None
    asia_low = facts.asia.low if facts.asia is not None else None
    if asia_high is None or asia_low is None:
        return None

    eq = facts.previous_day.equilibrium if facts.previous_day is not None else None
    if eq is None:
        return None

    # --- sweep detection ---
    if len(candles) < duration_candles:
        return None

    current_close = float(candles.iloc[-1]["close"])
    current_low = float(candles.iloc[-1]["low"])
    current_high = float(candles.iloc[-1]["high"])

    # Bullish sweep of Asia low
    if direction_pref in ("buy", "both"):
        bullish_sweep = close_back_rejection(
            candles.tail(duration_candles),
            asia_low,
            "bullish",
            acs,
            minimum_sweep_acs=sweep_minimum,
            maximum_sweep_acs=sweep_maximum,
        )
        if bullish_sweep:
            wick_ok = wick_rejection(
                candles.tail(1).iloc[0],
                asia_low,
                "bullish",
                acs,
            )
            if wick_ok and current_close > asia_low + touch_tol * pip_size:
                return _grabber_signal(
                    candles=candles,
                    facts=facts,
                    instrument_spec=instrument_spec,
                    settings=settings,
                    variant=variant,
                    direction=Direction.BUY,
                    asia_high=asia_high,
                    asia_low=asia_low,
                    eq=eq,
                    sweep_extreme=asia_low,
                    current_close=current_close,
                    dossier_mode=dossier_mode,
                    entry_model=entry_model,
                    current_low=current_low,
                )

    # Bearish sweep of Asia high
    if direction_pref in ("sell", "both"):
        bearish_sweep = close_back_rejection(
            candles.tail(duration_candles),
            asia_high,
            "bearish",
            acs,
            minimum_sweep_acs=sweep_minimum,
            maximum_sweep_acs=sweep_maximum,
        )
        if bearish_sweep:
            wick_ok = wick_rejection(
                candles.tail(1).iloc[0],
                asia_high,
                "bearish",
                acs,
            )
            if wick_ok and current_close < asia_high - touch_tol * pip_size:
                return _grabber_signal(
                    candles=candles,
                    facts=facts,
                    instrument_spec=instrument_spec,
                    settings=settings,
                    variant=variant,
                    direction=Direction.SELL,
                    asia_high=asia_high,
                    asia_low=asia_low,
                    eq=eq,
                    sweep_extreme=asia_high,
                    current_close=current_close,
                    dossier_mode=dossier_mode,
                    entry_model=entry_model,
                    current_low=current_low,
                )

    return None


def _grabber_signal(
    *,
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    settings: Dict[str, Any],
    variant: str,
    direction: Direction,
    asia_high: float,
    asia_low: float,
    eq: float,
    sweep_extreme: float,
    current_close: float,
    dossier_mode: bool,
    entry_model: str,
    current_low: float,
) -> Optional[Signal]:
    # stop/target mode selection
    if dossier_mode:
        sl_mode = "fixed"
        tp_mode = "structural"
    else:
        sl_mode = str(settings.get("sl_mode", "structural")).lower()
        tp_mode = str(settings.get("tp_mode", "structural")).lower()

    # stop price (default 30 pips in dossier mode when sl_mode is fixed)
    pip = instrument_spec.pip_size or 0.0001
    if sl_mode == "fixed":
        stop_distance = float(settings.get("fixed_stop", 30.0)) * pip
    else:
        stop_distance = None
    structural_stop = sweep_extreme

    # target price (dossier ladder in dossier mode, else target_choice)
    if dossier_mode:
        # Dossier target ladder: Asia opposite extreme -> daily pivot -> EQ -> 1:2 fallback.
        dossier_rungs = []
        if direction == Direction.BUY:
            dossier_rungs = [
                asia_high,
                facts.previous_day.pivots.get("R1") if facts.previous_day is not None else None,
                facts.previous_day.high if facts.previous_day is not None else None,
                eq,
            ]
        else:
            dossier_rungs = [
                asia_low,
                facts.previous_day.pivots.get("S1") if facts.previous_day is not None else None,
                facts.previous_day.low if facts.previous_day is not None else None,
                eq,
            ]
        dossier_rungs = [v for v in dossier_rungs if v is not None]
        ahead = [v for v in dossier_rungs if (direction == Direction.BUY and v > current_close) or (direction == Direction.SELL and v < current_close)]
        if ahead:
            target = min(ahead, key=lambda v: abs(v - current_close))
        else:
            # 1:2 fallback
            target = current_close + 0.0002 * int(direction.value) * 2
    else:
        target_choice = str(settings.get("target_choice", "asia_extreme")).lower()
        if direction == Direction.BUY:
            if target_choice in ("previous_day", "previous_day_extreme", "pdh", "previous_day_high"):
                target = facts.previous_day.high if facts.previous_day is not None else asia_high
            elif target_choice == "pivot":
                target = facts.previous_day.pivots.get("R1") if facts.previous_day is not None else asia_high
            else:
                target = (
                    asia_high
                    if current_close < asia_high
                    else (facts.previous_day.high if facts.previous_day is not None else facts.previous_day.pivots.get("R1") if facts.previous_day is not None else asia_high)
                )
        else:
            if target_choice in ("previous_day", "previous_day_extreme", "pdl", "previous_day_low"):
                target = facts.previous_day.low if facts.previous_day is not None else asia_low
            elif target_choice == "pivot":
                target = facts.previous_day.pivots.get("S1") if facts.previous_day is not None else asia_low
            else:
                target = (
                    asia_low
                    if current_close > asia_low
                    else (facts.previous_day.low if facts.previous_day is not None else facts.previous_day.pivots.get("S1") if facts.previous_day is not None else asia_low)
                )
        structural_target = target
        target_distance = abs(target - current_close) if target is not None else None

    return make_signal(
        name="grabber",
        variant=variant,
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=settings,
        structural_stop_price=structural_stop,
        structural_target_price=target,
        default_stop=stop_distance if stop_distance is not None else float(settings.get("fixed_stop", 30.0)) * pip,
        default_target=float(settings.get("fixed_target", 60.0)) * pip,
        default_distance_unit=settings.get(
            "distance_unit",
            "points" if instrument_spec.point_size else "pips",
        ),
        sl_mode=sl_mode,
        tp_mode=tp_mode,
        entry_model=entry_model,
        extra_reasons=("dossier_mode",) if dossier_mode else (),
    )
