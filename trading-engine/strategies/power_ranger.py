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
    # When dossier_rules is on, the box is resolved from a fixed session for the
    # whole day, not from whichever session is active now. That avoids the empty-
    # box problem the audit found when the active session is outside its window.
    # The session is selectable: opening_session can be Asia, London, or New York.
    # No single session is stated in the dossier for the Power Ranger; whatever is
    # chosen is flagged "not stated in the dossier" in the UI/docs.
    if dossier:
        opening_session = str(settings.get("opening_session", "New York"))
    else:
        opening_session = resolve_opening_session(settings, facts)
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
    breakout = candles.iloc[-3]
    retest = candles.iloc[-2]
    confirmation = candles.iloc[-1]
    # Dossier entry: enter on the retest candle's close back outside the range,
    # with no extra third candle. For NAS100 the dossier wants two-candle
    # confirmation (one gives direction, one confirms). The "no extra third
    # candle" rule is the default; an explicit confirmation_candles setting can
    # request more closes, and NAS100 still defaults to two in dossier mode.
    nas100 = instrument_spec.symbol.upper() in ("NAS100", "NASDAQ")
    required_closes = int(
        settings.get(
            "confirmation_candles",
            1 if not dossier else (2 if nas100 else 1),
        )
    )
    if required_closes < 1:
        raise ValueError("confirmation_candles must be a whole number of 1 or more.")
    confirmation_candles = candles.tail(required_closes)
    if len(candles) < required_closes + 2:
        return None
    if (
        breakout["close"] > range_high
        and retest["low"] <= range_high
        and retest["close"] > range_high
        and (confirmation_candles["close"] > retest["high"]).all()
    ):
        direction = Direction.BUY
        stop = float(retest["low"])
        target = facts.previous_day.pivots.get("R1")
    elif (
        breakout["close"] < range_low
        and retest["high"] >= range_low
        and retest["close"] < range_low
        and (confirmation_candles["close"] < retest["low"]).all()
    ):
        direction = Direction.SELL
        stop = float(retest["high"])
        target = facts.previous_day.pivots.get("S1")
    else:
        return None
    # Dossier stop/target: 50 pips and about 1:3, as ordinary fixed settings.
    # Range length (5, 15, 60 minutes) and opening session are selectable and
    # flagged "not stated in the dossier" when not the dossier default; they are
    # not forced to New York.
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
        resolve_opening_session(settings, facts),
        int(settings.get("range_minutes", 15)),
    )
    if levels is None:
        return False
    range_high, range_low = levels
    last_close = float(candles.iloc[-1]["close"])
    if direction == Direction.BUY:
        return last_close <= range_high
    return last_close >= range_low