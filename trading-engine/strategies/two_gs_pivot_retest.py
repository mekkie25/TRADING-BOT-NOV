"""2GS S8 daily pivot retest and macro pivot bounce."""

from dataclasses import replace
from math import isfinite
from zoneinfo import ZoneInfo

import pandas as pd

from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from indicators.pivot_points import calculate_pivot_points
from knowledge.operational_definitions import average_candle_sizes_by_active_days, wick_rejection
from strategies.the_flip import FlipReplay, playbook_inputs
from strategies.two_gs_asia import asia_signal


CONFIRMED_FIRST_PIVOT = "daily_confirmed_first_pivot"
TWO_GS_VARIANTS = ("daily_break_and_retest", "weekly_pivot_bounce", "monthly_s1_r1_bounce", CONFIRMED_FIRST_PIVOT)
JOHANNESBURG = ZoneInfo("Africa/Johannesburg")


def candle_range_rank(data):
    """Rank the completed 20-candle mean range among up to 500 observed means."""
    ranges = (data["high"] - data["low"]).rolling(20, min_periods=1).mean()
    window = ranges.rolling(500, min_periods=50)
    return (window.rank() - 0.5) / window.count()


def prepared_levels(data, key, chart_timeframe):
    prior = data.groupby(key).agg(high=("high", "max"), low=("low", "min"), close=("close", "last")).shift()
    records = [
        calculate_pivot_points(chart_timeframe, row.high, row.low, row.close).levels
        if pd.notna(row.close) else {}
        for row in prior.itertuples()
    ]
    levels = pd.DataFrame(records, index=prior.index).reindex(columns=["P", "R1", "R2", "R3", "R4", "S1", "S2", "S3"])
    return levels.reindex(key).set_axis(data.index)


def prepare_replay(candles, timeframe, symbol, parameters, *, variant, events=None):
    confirmed_first_pivot = variant == CONFIRMED_FIRST_PIVOT
    defaults = {"sl_mode": "structural"}
    if confirmed_first_pivot:
        defaults.update(sl_mode="volatility_scaled", sl_multiple=3.0, tp_mode="risk_multiple", target_r=2.0)
    settings = {**defaults, **parameters}
    data, assumptions = playbook_inputs(candles, timeframe, symbol, settings, events)
    data["ema_200"] = data["close"].ewm(span=200, min_periods=200, adjust=False).mean()
    data["daily_open"] = data.groupby("broker_day")["open"].transform("first")
    narrow_window = int(settings.get("pivot_narrow_bars", 5))
    width = float(settings.get("pivot_narrow_acs", 1.0)) * data["acs"]
    data["near_pivot"] = (
        data["high"].rolling(narrow_window).max().sub(data["low"].rolling(narrow_window).min()).le(width)
        & data["close"].sub(data["pivot"]).abs().le(width)
    )
    macro = variant not in ("daily_break_and_retest", CONFIRMED_FIRST_PIVOT)
    if variant == "weekly_pivot_bounce":
        levels = prepared_levels(data, data["broker_day"].dt.to_period("W"), "D1")
    elif variant == "monthly_s1_r1_bounce":
        levels = prepared_levels(data, data["broker_day"].dt.to_period("M"), "W1")
    else:
        levels = prepared_levels(data, data["broker_day"], "M5")
    data = data.join(levels)
    instrument = get_instrument_spec(symbol)
    length = TIMEFRAME_LENGTHS[timeframe]
    retest_bars = int(settings.get("pivot_retest_bars", 12))
    hold = int(settings.get("hold_candles", 2))
    if not 1 <= hold < retest_bars:
        raise ValueError("Pivot retest lookback must exceed the positive hold length.")
    entries = {}
    window = int(settings.get("entry_window_min", 90))
    eligible = data["entry_allowed"] & data["session_minute"].lt(window) & data["acs"].gt(0) & ~data["near_pivot"]
    stop_averages = None
    if confirmed_first_pivot:
        last_entry_day = settings.get("pivot_last_entry_day", 20)
        if isinstance(last_entry_day, bool) or not isinstance(last_entry_day, int) or not 1 <= last_entry_day <= 31:
            raise ValueError("Pivot last entry day must be a whole number from 1 to 31.")
        entry_days = data["closed_at"].dt.tz_convert(JOHANNESBURG).dt.day
        eligible &= entry_days.le(last_entry_day)
        range_rank = candle_range_rank(data)
        if settings.get("pivot_high_volatility_only", True):
            eligible &= range_rank.ge(0.75) & range_rank.lt(0.95)
        stop_days = settings.get("pivot_stop_acs_days", 1)
        if isinstance(stop_days, bool) or not isinstance(stop_days, int) or stop_days < 0:
            raise ValueError("Pivot stop lookback must be a non-negative whole number of active dates.")
        if settings["sl_mode"] == "volatility_scaled" and stop_days > 0:
            stop_averages = average_candle_sizes_by_active_days(data, stop_days)
    for index in data.index[eligible]:
        row = data.iloc[index]
        stamp = row.closed_at.to_pydatetime()
        for side, chain in ((1, ("R1", "R2", "R3", "R4")), (-1, ("S1", "S2", "S3"))):
            if confirmed_first_pivot and (index == 0 or side * (row.close - data["close"].iat[index - 1]) <= 0):
                continue
            tolerance = float(settings.get("hold_wick_tolerance_acs", 0.25)) * row.acs
            checks = []
            for label, level in (("200 EMA", row.ema_200), ("Daily Flip", row.daily_open), ("VWAP", row.vwap)):
                if side * (row.close - level) > 0:
                    checks.append(label)
            if abs(row.close - (row.pdl if side == 1 else row.pdh)) <= row.acs:
                checks.append("Previous-day extreme")
            if not checks:
                continue
            if confirmed_first_pivot:
                keys = chain[:1]
            elif not macro:
                keys = chain[:-1]
            elif variant == "weekly_pivot_bounce":
                keys = ("P",)
            else:
                keys = ("S1",) if side == 1 else ("R1",)
            for key in keys:
                level = row[key]
                if not isfinite(level):
                    continue
                wick = "low" if side == 1 else "high"
                if macro:
                    if not wick_rejection(row, level, "bullish" if side == 1 else "bearish",
                                          float(settings.get("rejection_wick_fraction", 0.5))):
                        continue
                    stop = row[wick]
                    targets = [row[column] for column in ("P", *chain) if side * (row[column] - row.close) > 0]
                else:
                    if index < hold + 1:
                        continue
                    recent = data.iloc[max(0, index - retest_bars):index + 1]
                    held = recent.tail(hold)
                    if not held["time"].diff().iloc[1:].eq(length).all():
                        continue
                    retest = side * (held[wick] - level)
                    if not (
                        -tolerance <= retest.iat[0] <= tolerance
                        and (side * (held["close"] - level)).gt(0).all()
                        and retest.ge(-tolerance).all()
                    ):
                        continue
                    prior = recent.iloc[:-hold]
                    if len(prior) < 2 or prior["time"].iat[-1] + length != held["time"].iat[0]:
                        continue
                    closes = side * (prior["close"] - level)
                    crossings = closes.gt(0) & closes.shift().le(0) & prior["time"].diff().eq(length)
                    if not crossings.any() or not closes.loc[crossings[crossings].index[-1]:].gt(0).all():
                        continue
                    stop = min(level, held[wick].min()) if side == 1 else max(level, held[wick].max())
                    targets = [row[chain[chain.index(key) + 1]]]
                if (confirmed_first_pivot or settings.get("tp_mode", "structural") == "structural") and not any(
                    side * (target - row.close) > 0 for target in targets
                ):
                    continue
                candidate = asia_signal(
                    "two_gs_pivot_retest", variant, row, side, instrument, settings,
                    structural_stop=stop, target_levels=targets, invalidation=level,
                    fixed_stop=float(settings.get("pivot_fixed_stop", 45.0)), reasons=checks,
                )
                if candidate is not None:
                    if stop_averages is not None:
                        distance = float(settings["sl_multiple"]) * stop_averages[index]
                        if not isfinite(distance) or distance <= 0:
                            continue
                        target_distance = candidate.target_distance
                        if candidate.tp_mode == "risk_multiple":
                            target_distance = candidate.target_r_multiple * distance
                        candidate = replace(candidate, stop_distance=distance, target_distance=target_distance)
                    if confirmed_first_pivot:
                        candidate.definition_parameters.update(
                            pivot_level=key, pivot_entry_day=int(entry_days.iat[index]),
                            pivot_range_rank=float(range_rank.iat[index]) if pd.notna(range_rank.iat[index]) else None,
                        )
                    candidate.session = "London" if symbol == "XAUUSD" else "New York"
                    entries[stamp] = candidate
                    break
            if stamp in entries:
                break
    return FlipReplay(entries, {}, assumptions)
