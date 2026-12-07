"""513 ADR scale-in (mentor dossier; master file Section 3.16).

This is NOT an EMA cross. It is an average-daily-range scale-in:

  * Daily bias comes from the previous day's close against the Daily Flip
    level (falling back to the previous day's equilibrium). Bearish bias ->
    sells only; bullish bias -> buys only.
  * The first entry is taken when price closes back through the point of
    control (POC) or the Asia high (bearish bias), or through the POC or the
    Asia low (bullish bias). The candle must have traded on the far side of
    the level and close back on the trade side, so the entry is on a closed
    candle and never a pending order.
  * Further entries are allowed every ADR x 1.25 away from the base level,
    again only on a close back through the band (scale-in, never averaging
    down silently).
  * Target: 75% of ADR from the entry.
  * Stop: the ADR extreme (one ADR step beyond the base level) or a fixed 60
    points, whichever the caller selects. Every number is a setting.

This module only reports a signal. Trade limits, sizing and management live
in the risk and execution layers. No EMA cross is used anywhere.
"""

import math
from typing import Dict, Optional

import numpy as np
import pandas as pd

from broker.instrument_specs import InstrumentSpec
from engine.models import Direction, Signal
from strategies.common import instrument_default_distance_unit, make_signal
from strategies.context import MarketFacts

VARIANTS = ("adr_scale_in",)
DEFAULT_NAME = "five_thirteen"


def average_daily_range(
    candles: pd.DataFrame,
    lookback_days: int = 20,
) -> Optional[float]:
    """Mean high-low range of completed UTC days in the supplied candles."""
    if lookback_days < 1:
        raise ValueError("average_daily_range_lookback_days must be 1 or more.")
    if not {"time", "high", "low"}.issubset(candles.columns) or candles.empty:
        return None
    times = pd.to_datetime(candles["time"], utc=True, errors="coerce")
    if times.isna().any():
        return None
    daily = candles.assign(_day=times.dt.date).groupby("_day").agg(
        high=("high", "max"),
        low=("low", "min"),
    )
    # The newest grouped day is the current (possibly partial) day, so it is
    # excluded; only completed days are used.
    if len(daily) < 2:
        return None
    completed = daily.iloc[:-1].tail(lookback_days)
    ranges = (completed["high"] - completed["low"]).to_numpy(dtype=float)
    ranges = ranges[np.isfinite(ranges) & (ranges > 0)]
    if len(ranges) == 0:
        return None
    return float(ranges.mean())


def _daily_bias(facts: MarketFacts) -> Optional[Direction]:
    daily_flip = facts.daily_flip.level
    close = facts.previous_day.close
    equilibrium = facts.previous_day.equilibrium
    if daily_flip is not None and close is not None:
        return Direction.BUY if close >= daily_flip else Direction.SELL
    if close is not None and equilibrium is not None:
        return Direction.BUY if close >= equilibrium else Direction.SELL
    return None


def evaluate(
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Optional[Dict[str, object]] = None,
    variant: str = "adr_scale_in",
) -> Optional[Signal]:
    if variant not in VARIANTS:
        raise ValueError(f"Unknown 513 variant: {variant}.")
    if len(candles) < 3:
        return None
    settings = dict(parameters or {})

    adr = average_daily_range(
        candles,
        int(settings.get("average_daily_range_lookback_days", 20)),
    )
    if adr is None or not math.isfinite(adr) or adr <= 0:
        return None

    bias = _daily_bias(facts)
    if bias is None:
        return None

    profile = facts.volume_profile
    poc = profile.poc
    asia_high = facts.asia.high
    asia_low = facts.asia.low

    if bias == Direction.SELL:
        levels = [level for level in (poc, asia_high) if level is not None]
        if not levels:
            return None
        base = min(levels)
        step = adr * float(settings.get("adr_step_multiple", 1.25))
        max_entries = int(settings.get("scale_in_levels", 3))
        previous = candles.iloc[-2]
        current = candles.iloc[-1]
        prev_close = float(previous["close"])
        close = float(current["close"])
        high = float(current["high"])
        matched_band = None
        for level_index in range(max_entries):
            band = base + step * level_index
            # Traded at/above the band and closed back below it.
            if high >= band and close < band and prev_close >= band:
                matched_band = band
                break
        if matched_band is None:
            return None
        entry_reference = close
        target = entry_reference - adr * float(settings.get("adr_target_fraction", 0.75))
        structural_stop = matched_band + step
    else:
        levels = [level for level in (poc, asia_low) if level is not None]
        if not levels:
            return None
        base = max(levels)
        step = adr * float(settings.get("adr_step_multiple", 1.25))
        max_entries = int(settings.get("scale_in_levels", 3))
        previous = candles.iloc[-2]
        current = candles.iloc[-1]
        prev_close = float(previous["close"])
        close = float(current["close"])
        low = float(current["low"])
        matched_band = None
        for level_index in range(max_entries):
            band = base - step * level_index
            if low <= band and close > band and prev_close <= band:
                matched_band = band
                break
        if matched_band is None:
            return None
        entry_reference = close
        target = entry_reference + adr * float(settings.get("adr_target_fraction", 0.75))
        structural_stop = matched_band - step

    direction = bias
    settings.setdefault("tp_mode", "structural")
    settings.setdefault("sl_mode", "fixed")
    settings.setdefault("fixed_stop", 60.0)
    settings.setdefault("fixed_target", adr * float(settings.get("adr_target_fraction", 0.75)))
    unit = str(settings.get("distance_unit", instrument_default_distance_unit(instrument_spec)))

    # 513 is an ADR scale-in (average daily range, 20-day lookback, 75% ADR target,
    # ADR-1.25 scale-in steps). The Daily-Flip bias and the rejection-close entry
    # rule used here are NOT in the dossier. The dossier (Section 3.16 / 513) gives
    # the ADR scale-in idea: sell at POC or Asia high when daily bias is bearish,
    # step in every ADR x 1.25, target 75% ADR, stop the ADR extreme or a fixed 60.
    # What the dossier does NOT say:
    #   * It does not say to derive the daily direction from the Daily Flip vs the
    #     previous close. That Daily-Flip bias is an assumption, not a dossier rule.
    #   * It does not state the exact "traded on the far side and close back through
    #     the band" entry candle rule. That rejection-close entry is an assumption.
    # The 5/13 EMA cross version is also not in the dossier.
    #
    # Scale-in is NOT modelled here: the simulator holds one trade at a time. The
    # dossier's multiple entries (POC/Asia high base, then ADR x 1.25 steps) would
    # be separate scale-in trades; this module only reports the first entry signal
    # at the band, and any further scale-in steps are left to the execution layer.

    return make_signal(
        name=DEFAULT_NAME,
        variant=variant,
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=settings,
        structural_stop_price=structural_stop,
        structural_target_price=target,
        default_stop=float(settings.get("fixed_stop", 60.0)),
        default_target=float(settings.get("fixed_target", adr)),
        default_distance_unit=unit,  # type: ignore[arg-type]
    )
