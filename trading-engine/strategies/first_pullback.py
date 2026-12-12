"""First pullback in a trend with configurable impulse retracement bounds."""

from typing import Dict, Optional

import pandas as pd

from broker.instrument_specs import InstrumentSpec
from engine.models import Direction, Signal
from strategies.common import instrument_default_distance_unit, make_signal
from strategies.context import MarketFacts


def evaluate(
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Optional[Dict[str, object]] = None,
) -> Optional[Signal]:
    if len(candles) < 3 or facts.ema_200 is None or facts.average_candle_size is None:
        return None
    settings = parameters or {}
    impulse = candles.iloc[-3]
    pullback = candles.iloc[-2]
    current = candles.iloc[-1]
    minimum = float(settings.get("pullback_min_fraction", 0.3))
    maximum = float(settings.get("pullback_max_fraction", 0.6))
    if not 0 <= minimum <= maximum <= 1:
        raise ValueError("Pullback fractions must satisfy 0 <= minimum <= maximum <= 1.")
    impulse_range = float(impulse["high"] - impulse["low"])
    if impulse_range <= 0:
        # A flat impulse candle (high equals low) has no trend to pull back from.
        return None
    if (
        impulse["close"] > impulse["open"]
        and impulse["close"] > facts.ema_200
        and pullback["low"] < impulse["close"]
        and pullback["low"] >= impulse["high"] - impulse_range * maximum
        and pullback["low"] <= impulse["high"] - impulse_range * minimum
        and current["close"] > pullback["high"]
    ):
        direction, stop, target = Direction.BUY, float(pullback["low"]), facts.previous_day.pivots.get("R1")
    elif (
        impulse["close"] < impulse["open"]
        and impulse["close"] < facts.ema_200
        and pullback["high"] > impulse["close"]
        and pullback["high"] <= impulse["low"] + impulse_range * maximum
        and pullback["high"] >= impulse["low"] + impulse_range * minimum
        and current["close"] < pullback["low"]
    ):
        direction, stop, target = Direction.SELL, float(pullback["high"]), facts.previous_day.pivots.get("S1")
    else:
        return None
    return make_signal(
        name="first_pullback",
        variant="trend_pullback",
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=parameters,
        structural_stop_price=stop,
        structural_target_price=target,
        default_stop=30,
        default_target=60,
        default_distance_unit=instrument_default_distance_unit(instrument_spec),
    )


TWO_GS_VARIANTS = ("impulse_hold", "daily_flip_hold", "fixed_gold_example")


def prepare_replay_2gs(candles, timeframe, symbol, parameters, *, variant, events=None):
    from broker.instrument_specs import get_instrument_spec
    from data.timeframes import TIMEFRAME_LENGTHS
    from strategies.the_flip import FlipReplay, playbook_inputs
    from strategies.two_gs_asia import asia_signal

    settings = {
        "sl_mode": "fixed" if variant == "fixed_gold_example" else "structural",
        "tp_mode": "fixed" if variant == "fixed_gold_example" else "structural",
        **parameters,
    }
    data, assumptions = playbook_inputs(candles, timeframe, symbol, settings, events)
    data["ema_200"] = data["close"].ewm(span=200, min_periods=200, adjust=False).mean()
    data["daily_open"] = data.groupby("broker_day")["open"].transform("first")
    data["r2"] = data["pivot"] + data["pdh"] - data["pdl"]
    data["s2"] = data["pivot"] - data["pdh"] + data["pdl"]
    instrument = get_instrument_spec(symbol)
    length = TIMEFRAME_LENGTHS[timeframe]
    lower = float(settings.get("pullback_min_fraction", 0.3))
    upper = float(settings.get("pullback_max_fraction", 0.6))
    if not 0 <= lower <= upper <= 1:
        raise ValueError("Pullback fractions must satisfy 0 <= minimum <= maximum <= 1.")
    impulse_bars = int(settings.get("impulse_bars", 3))
    if impulse_bars < 1:
        raise ValueError("The impulse must include at least one candle.")
    window = int(settings.get("entry_window_min", 90))
    minimum_impulse = float(settings.get("impulse_min_acs", 2.0))
    entries = {}
    for _, session in data.loc[data["session_minute"].between(0, window, inclusive="left")].groupby("session_day"):
        impulse = None
        retrace = None
        prior_time = None
        for index in session.index:
            row = data.iloc[index]
            if prior_time is not None and row.time - prior_time != length:
                break
            prior_time = row.time
            if not row.acs > 0:
                continue
            if impulse is None:
                sequence = session.loc[:index].tail(impulse_bars)
                if len(sequence) != impulse_bars:
                    continue
                move = row.close - sequence["open"].iat[0]
                side = 1 if move > 0 else -1
                if (side * move < minimum_impulse * row.acs
                        or (side * (sequence["close"] - sequence["open"]) <= 0).any()
                        or not side * (row.close - row.ema_200) > 0):
                    continue
                origin = sequence["low"].min() if side == 1 else sequence["high"].max()
                extreme = sequence["high"].max() if side == 1 else sequence["low"].min()
                impulse = (side, origin, extreme)
                continue
            side, origin, extreme = impulse
            outer = row.high if side == 1 else row.low
            inner = row.low if side == 1 else row.high
            if side * (row.close - origin) <= 0:
                break
            if retrace is None and side * (outer - extreme) > 0:
                impulse = (side, origin, outer)
                continue
            depth = side * (extreme - inner) / abs(extreme - origin)
            if depth > upper:
                break
            if retrace is None:
                if depth >= lower:
                    retrace = row
                continue
            if retrace is not None and not side * (row.close - (retrace.high if side == 1 else retrace.low)) > 0:
                if side * (inner - (retrace.low if side == 1 else retrace.high)) < 0:
                    retrace = row
                continue
            extreme_on_retest = min(row.low, retrace.low) if side == 1 else max(row.high, retrace.high)
            if variant == "daily_flip_hold" and not (
                abs(extreme_on_retest - row.daily_open) <= row.acs * float(settings.get("touch_distance_acs", 0.25))
                and side * (row.close - row.daily_open) > 0
            ):
                break
            if row.entry_allowed:
                levels = (row.r1, row.r2, extreme, row.vwap, row.ema_200) if side == 1 else (
                    row.s1, row.s2, extreme, row.vwap, row.ema_200,
                )
                candidate = asia_signal(
                    "two_gs_first_pullback", variant, row, side, instrument, settings,
                    structural_stop=extreme_on_retest, target_levels=levels, invalidation=origin,
                    fixed_stop=float(settings.get("pullback_fixed_stop", 100.0)), target_r=1.0,
                    reasons=("Trend impulse", "First pullback held"),
                )
                if candidate is not None:
                    candidate.session = "London" if symbol == "XAUUSD" else "New York"
                    entries[row.closed_at.to_pydatetime()] = candidate
            break
    return FlipReplay(entries, {}, assumptions)
