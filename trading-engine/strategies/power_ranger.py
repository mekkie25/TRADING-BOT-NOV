"""Power Ranger: opening-range breakout, retest, then a confirming close (spec Section 3.5).

Steps (all on completed candles, never a pending order):
  1. Mark the high and low of the first 15 minutes of the session open
     (the Asia open works too: set opening_session to "Asia").
  2. A candle closes outside the range (the breakout).
  3. The next candle retests the broken edge and closes back in the breakout direction.
  4. The next candle closes beyond the retest candle's high (buy) or low (sell).
     The signal fires on that close. This module only reports a signal.

Defaults follow the spec: fixed 40 stop and 120 target (units depend on the
instrument). The older structural stop (retest candle extreme) and the previous
day R1/S1 target are still available: pass sl_mode "structural" and
tp_mode "structural".

Dossier mode (dossier_rules=True), from STRATEGY_DOSSIER_PASS2 section D:
the entry is the retest candle closing outside the range again (no extra
third candle), 50 stop, about 1:3, no time cut-off. NOT stated in the dossier
and so selectable and unverified: the range length (range_minutes: 5, 15 or 60;
the mentors name 2-minute, 5-minute and 1-hour boxes), and which session open
the box is built from (opening_session; New York is only a default).

What is NOT here, on purpose:
  * The spec's buy-stop / sell-stop entry above the retest high. Project rule:
    no pending orders, entries only on a confirmed candle close (AGENTS.md rule 10).
  * Red / Black Ranger variants (spec marks the rules as a gap).
  * News and "price not trapped in the box" pre-trade checks.
  * Max trades a day: risk and trade-limit rules (Step 4).
"""

from typing import Dict, Optional

import pandas as pd

from broker.instrument_specs import InstrumentSpec
from engine.models import Direction, Signal
from strategies.two_gs_asia import asia_signal
from strategies.common import (
    instrument_default_distance_unit,
    make_signal,
    opening_range,
    resolve_opening_session,
)
from strategies.context import MarketFacts
from strategies.stop_presets import preset_stop, preset_unit


def evaluate(
    candles: pd.DataFrame,
    timeframe: str,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Optional[Dict[str, object]] = None,
) -> Optional[Signal]:
    if len(candles) < 3:
        return None
    # Spec defaults: fixed stop and target. Callers can still choose another mode.
    settings = dict(parameters or {})
    # A named stop preset (gold 30/40/50/100, US30 40/60, indices 30, NAS 50,
    # OES 52) is selectable instead of the code silently choosing one.
    preset = preset_stop(instrument_spec.symbol, settings.get("stop_preset", ""))
    if preset is not None:
        settings["fixed_stop"] = preset
        settings["fixed_stop_unit"] = preset_unit(
            settings.get("stop_preset", ""),
            instrument_default_distance_unit(instrument_spec),
        )
    settings.setdefault("sl_mode", "fixed")
    settings.setdefault("tp_mode", "fixed")
    dossier = bool(settings.get("dossier_rules", False))
    # The dossier says the New York opening range, with no short cut-off. Resolve
    # the box from the New York open even when New York's first hour is over.
    opening_session = (
        str(settings.get("opening_session", "New York"))
        if dossier
        else resolve_opening_session(settings, facts)
    )
    duration = int(settings.get("range_minutes", 15))
    levels = opening_range(
        candles,
        timeframe,
        facts.current_time,
        opening_session,
        duration,
    )
    if levels is None:
        return None
    range_high, range_low = levels
    # Extra closes AFTER the retest candle.
    #   Legacy (default): 1, the spec's confirming close beyond the retest
    #   extreme. Unchanged from before.
    #   Dossier mode: 0. STRATEGY_DOSSIER_PASS2 section D describes: a 5-minute
    #   close outside the range, then the next candle retests the range and
    #   closes outside again, and that is the entry. The NAS100 "two-candle
    #   formation" (one candle for direction, one to confirm) is read as that
    #   same break candle plus retest candle. confirmation_candles can still
    #   ask for extra closes beyond the retest extreme on any instrument.
    # (The old code compared the retest candle with itself when 2 was asked
    # for, so a NAS100 dossier signal could never fire. Fixed here.)
    required_closes = int(settings.get("confirmation_candles", 0 if dossier else 1))
    if required_closes < 0:
        raise ValueError("confirmation_candles must be a whole number of 0 or more.")
    if len(candles) < required_closes + 2:
        return None
    breakout = candles.iloc[-(required_closes + 2)]
    retest = candles.iloc[-(required_closes + 1)]
    confirmation_candles = candles.tail(required_closes) if required_closes else None
    if (
        breakout["close"] > range_high
        and retest["low"] <= range_high
        and retest["close"] > range_high
        and (confirmation_candles is None or (confirmation_candles["close"] > retest["high"]).all())
    ):
        direction = Direction.BUY
        stop = float(retest["low"])
        target = facts.previous_day.pivots.get("R1")
    elif (
        breakout["close"] < range_low
        and retest["high"] >= range_low
        and retest["close"] < range_low
        and (confirmation_candles is None or (confirmation_candles["close"] < retest["low"]).all())
    ):
        direction = Direction.SELL
        stop = float(retest["high"])
        target = facts.previous_day.pivots.get("S1")
    else:
        return None
    # Dossier: a 50-pip stop and about 1:3. Both stay ordinary fixed settings;
    # the volatility-scaled and structural modes are still selectable.
    default_stop = float(settings.get("dossier_stop", 50.0)) if dossier else 40.0
    default_target = (
        float(settings.get("dossier_target", default_stop * 3.0)) if dossier else 120.0
    )
    return make_signal(
        name="power_ranger",
        variant="15m_range_5m_retest",
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=settings,
        structural_stop_price=stop,
        structural_target_price=target,
        default_stop=default_stop,
        default_target=default_target,
        default_distance_unit=instrument_default_distance_unit(instrument_spec),
    )


def breakout_killed(
    candles: pd.DataFrame,
    timeframe: str,
    facts: MarketFacts,
    direction: Direction,
    parameters: Optional[Dict[str, object]] = None,
) -> bool:
    """Kill rule (spec 3.5): True if the latest candle closed back inside the range.

    The simulator or trade manager calls this after the trade is open.
    """
    if direction not in (Direction.BUY, Direction.SELL):
        raise ValueError("direction must be Direction.BUY or Direction.SELL.")
    if len(candles) == 0:
        return False
    settings = parameters or {}
    levels = opening_range(
        candles,
        timeframe,
        facts.current_time,
        (
            str(settings.get("opening_session", "New York"))
            if settings.get("dossier_rules")
            else resolve_opening_session(settings, facts)
        ),
        int(settings.get("range_minutes", 15)),
    )
    if levels is None:
        return False
    range_high, range_low = levels
    last_close = float(candles.iloc[-1]["close"])
    if direction == Direction.BUY:
        return last_close <= range_high
    return last_close >= range_low


TWO_GS_VARIANTS = ("retest", "two_candle_confirmation")


def evaluate_2gs(bars, low, high, first_side, first_close, sides_taken, instrument, variant, parameters):
    settings = dict(parameters)
    count = 3 if instrument.symbol == "NAS100" and (
        variant == "two_candle_confirmation" or settings.get("nas_two_candle", False)
    ) else 2
    if len(bars) <= count:
        return None
    if high - low >= instrument.price_distance(float(settings.get("range_switch", 100.0)), "points"):
        return None
    before, breakout, retest, *confirmation = list(bars)[-count - 1:]
    if not low <= before.close <= high:
        return None
    side = 1 if breakout.close > high else -1 if breakout.close < low else 0
    if not side:
        return None
    boundary = high if side == 1 else low
    wick = retest.low if side == 1 else retest.high
    depth = side * (wick - boundary)
    touch = float(settings.get("touch_distance_acs", 0.25)) * retest.acs
    wick_allowance = float(settings.get("hold_wick_tolerance_acs", 0.25)) * retest.acs
    if not (-wick_allowance <= depth <= touch and side * (retest.close - boundary) > 0
            and side * (retest.close - retest.open) > 0):
        return None
    if confirmation and not all(side * (row.close - boundary) > 0 for row in confirmation):
        return None
    settings.setdefault("tp_mode", "risk_multiple")
    settings.setdefault("be_rule", "half_target")
    return asia_signal(
        "two_gs_power_ranger", variant, bars[-1], side, instrument, settings,
        structural_stop=wick, target_levels=(), invalidation=boundary,
        fixed_stop=float(settings.get("ranger_stop_points", 40.0)), target_r=3.0,
        reasons=("New York opening range", "Breakout candle closed outside", "Next candle retested and rejected"),
    )
