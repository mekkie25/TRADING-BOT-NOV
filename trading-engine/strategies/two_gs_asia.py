"""Causal Asia session data and exits shared by the 2GS Asia setups."""

from collections import deque
from dataclasses import dataclass
from math import isfinite

import pandas as pd

from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction, Signal
from knowledge.economic_calendar import analyze_economic_calendar
from strategies.the_flip import CALENDAR_DIR, _news_blocks


@dataclass
class Sweep:
    side: int
    extreme: float
    index: int


@dataclass
class Replay:
    signals: dict
    assumptions: list


class AsiaReplay:
    needs_candles = False

    def __init__(self, name, timeframe, symbols, variant, evaluate):
        self.name = name
        self.timeframe = timeframe
        self.symbols = symbols
        self.variant = variant
        self.parameters = {}
        self.evaluate = evaluate
        self.replay = Replay({}, [])

    def prepare(self, candles):
        self.replay = replay(
            self.evaluate, candles, self.timeframe, self.symbols[0], self.variant, self.parameters,
            strategy_id=self.name,
        )

    def on_bar(self, context):
        return self.replay.signals.get(context.current_time)


def replay(evaluate, candles, timeframe, symbol, variant, parameters, events=None, strategy_id=None):
    settings = dict(parameters)
    frame = candles.reset_index(drop=True).copy()
    frame["time"] = pd.to_datetime(frame["time"], utc=True)
    frame["closed_at"] = frame["time"] + TIMEFRAME_LENGTHS[timeframe]
    local = frame["time"].dt.tz_convert("Africa/Johannesburg").dt.tz_localize(None)
    minutes = local.dt.hour * 60 + local.dt.minute
    frame["asia_day"] = local.dt.normalize()
    selected_window = str(settings.get("asia_window", "01:00-06:00"))
    windows = {"01:00-06:00": (60, 360), "00:00-05:00": (0, 300)}
    if selected_window not in windows:
        raise ValueError("Asia window must be 01:00-06:00 or 00:00-05:00 SAST.")
    start, end = windows[selected_window]
    duration = TIMEFRAME_LENGTHS[timeframe].total_seconds() / 60
    during_asia = minutes.ge(start) & (minutes + duration).le(end)
    frame["after_asia"] = minutes.ge(end)
    observed = frame.loc[during_asia].copy()
    if settings.get("asia_use_body", False):
        observed["high"] = observed[["open", "close"]].max(axis=1)
        observed["low"] = observed[["open", "close"]].min(axis=1)
    levels = observed.groupby("asia_day").agg(
        high=("high", "max"), low=("low", "min"), bars=("close", "size")
    )
    coverage = float(settings.get("asia_min_coverage", 0.8))
    if not 0 < coverage <= 1:
        raise ValueError("Asia coverage must be above zero and at most one.")
    levels = levels.loc[levels["bars"].ge((end - start) / duration * coverage)]

    ny_open = frame["time"].dt.tz_convert("America/New_York").dt.tz_localize(None)
    broker_day = (ny_open + pd.Timedelta(hours=7)).dt.normalize()
    daily = frame.groupby(broker_day).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last"),
    )
    prior = daily.shift()
    pivot = prior[["high", "low", "close"]].mean(axis=1, skipna=False)
    daily_range = prior["high"] - prior["low"]
    for name, values in {
        "pdh": prior["high"], "pdl": prior["low"], "eq": (prior["high"] + prior["low"]) / 2,
        "pivot": pivot, "r1": 2 * pivot - prior["low"], "s1": 2 * pivot - prior["high"],
        "r2": pivot + daily_range, "s2": pivot - daily_range,
        "adr": (daily["high"] - daily["low"]).rolling(int(settings.get("adr_days", 20))).mean().shift(),
    }.items():
        frame[name] = broker_day.map(values)
    frame["acs"] = (frame["high"] - frame["low"]).shift().rolling(int(settings.get("acs_lookback", 20))).mean()
    for label, timezone, open_minute in (("london", "Europe/London", 480), ("new_york", "America/New_York", 570)):
        open_local = frame["time"].dt.tz_convert(timezone)
        close_local = frame["closed_at"].dt.tz_convert(timezone)
        since_open = close_local.dt.hour * 60 + close_local.dt.minute - open_minute
        frame[f"{label}_minutes"] = open_local.dt.hour * 60 + open_local.dt.minute - open_minute
        frame[label] = close_local.dt.day_of_week.lt(5) & since_open.ge(0) & since_open.lt(
            int(settings.get("entry_window_min", 90))
        )
    allow_london = (
        (symbol != "XAUUSD" or settings.get("gold_london", True))
        and (symbol not in ("US30", "NAS100") or settings.get("us_index_london", False))
    )
    assumptions = []
    if events is None and settings.get("news_events", True):
        report = analyze_economic_calendar(
            CALENDAR_DIR, frame["time"].iat[0].to_pydatetime(), pd.Timedelta(days=365).to_pytimedelta()
        )
        events = report.events
        if not events:
            assumptions.append("2GS Asia: no local historical news events were available for this replay.")
    frame["news_blocked"] = _news_blocks(frame, events or (), settings)
    entries = {}
    instrument = get_instrument_spec(symbol)
    if strategy_id == "two_gs_513":
        from data import bar_store
        from strategies.five_thirteen import causal_poc

        frame["broker_day"] = broker_day
        frame["daily_open"] = broker_day.map(daily["open"])
        frame["previous_open"] = broker_day.map(prior["open"])
        frame["previous_close"] = broker_day.map(prior["close"])
        minute = candles if timeframe == "M1" else bar_store.load_candles(
            symbol, "M1", start=frame["time"].iat[0] - pd.Timedelta(days=1), end=frame["closed_at"].iat[-1],
        )
        unit = "points" if instrument.point_size else "pips"
        bin_size = instrument.price_distance(float(settings.get("profile_bin_units", 5.0)), unit)
        if not isfinite(bin_size) or bin_size <= 0:
            raise ValueError("The volume-profile bin size must be positive.")
        frame["poc"] = causal_poc(frame, minute, bin_size)
        if frame["poc"].isna().all():
            assumptions.append("513: no stored M1 tick volume was available for POC-based entries or exits.")
    if strategy_id in ("two_gs_power_ranger", "two_gs_intra_range", "two_gs_first_five_fade"):
        groups = opening_groups(frame, strategy_id, duration, allow_london, settings)
    elif strategy_id == "two_gs_grids":
        groups = ((bars, 0.0, float("inf"), None, ()) for _, bars in frame.groupby("asia_day"))
    else:
        groups = (
            (bars, float(levels.at[day, "low"]), float(levels.at[day, "high"]), None, ())
            for day, bars in frame.loc[frame["after_asia"]].groupby("asia_day")
            if day in levels.index
        )
    for bars, low, high, opening_session, opening_bars in groups:
        if high <= low:
            continue
        seen = deque(opening_bars, maxlen=64)
        first_side = 0
        first_close = None
        sides_taken = set()
        for row in bars.itertuples(index=False):
            if row.high > high:
                sides_taken.add(1)
            if row.low < low:
                sides_taken.add(-1)
            if not first_side and len(sides_taken) == 1:
                first_side = next(iter(sides_taken))
            if first_close is None and (
                (first_side == 1 and row.close > high) or (first_side == -1 and row.close < low)
            ):
                first_close = row.time
            session = opening_session or ("New York" if row.new_york else "London" if row.london and allow_london else None)
            if seen and row.time - seen[-1].time != TIMEFRAME_LENGTHS[timeframe]:
                seen.clear()
            seen.append(row)
            # Keep monitoring the setup outside the execution window, but only
            # publish entries inside the selected clock window.
            if session and not row.news_blocked:
                candidate = evaluate(seen, low, high, first_side, first_close, sides_taken, instrument, variant, settings)
                if candidate is not None:
                    candidate.session = session
                    entries[row.closed_at.to_pydatetime()] = candidate
    return Replay(entries, assumptions)


def opening_groups(frame, strategy_id, duration, allow_london, parameters):
    settings = dict(parameters)
    first_five = strategy_id == "two_gs_first_five_fade"
    box_minutes = 5 if first_five else 15
    window = int(settings.get("first_five_window_min", 60)) if first_five else int(settings.get("entry_window_min", 90))
    sessions = [("new_york", "New York")]
    if first_five and allow_london:
        sessions.append(("london", "London"))
    for key, session in sessions:
        minutes = frame[f"{key}_minutes"]
        candidates = frame.loc[minutes.ge(0) & minutes.lt(window) & frame[key]]
        for _, bars in candidates.groupby("asia_day"):
            opening = bars.loc[bars[f"{key}_minutes"].lt(box_minutes)]
            later = bars.loc[bars[f"{key}_minutes"].ge(box_minutes)]
            if len(opening) != box_minutes / duration or later.empty:
                continue
            yield (
                later, float(opening["low"].min()), float(opening["high"].max()), session,
                list(opening.tail(1).itertuples(index=False)),
            )


def completed_sweeps(bars, low, high, settings):
    """Return sweeps completed on the current close, with their own extremes."""
    if not bars:
        return []
    row = bars[-1]
    if not low < row.close < high or not isfinite(row.acs) or row.acs <= 0:
        return []
    window = int(settings.get("sweep_window_candles", 3))
    if not 1 <= window <= 32:
        raise ValueError("Sweep reclaim window must be between 1 and 32 candles.")
    minimum = float(settings.get("sweep_minimum_acs", 0.1))
    maximum = float(settings.get("sweep_maximum_acs", 2.0))
    recent = list(bars)[-window:]
    results = []
    for side, boundary, wick in ((1, low, "low"), (-1, high, "high")):
        start = next((index + 1 for index in range(len(recent) - 2, -1, -1)
                      if side * (recent[index].close - boundary) > 0), 0)
        outside = [index for index in range(start, len(recent))
                   if side * (boundary - getattr(recent[index], wick)) > 0]
        if outside:
            extreme = min(side * getattr(recent[index], wick) for index in outside) * side
            size = side * (boundary - extreme) / row.acs
            if minimum <= size <= maximum:
                results.append(Sweep(side, extreme, len(bars) - len(recent) + outside[0]))
    return results


def asia_signal(name, variant, row, side, instrument, settings, *,
                structural_stop, target_levels, invalidation, fixed_stop, target_r=2.0,
                partial_percentages=(0.0, 0.0), fallback=(1.0, 2.0, 3.0), reasons=()):
    if not isfinite(row.acs) or row.acs <= 0:
        return None
    unit = "points" if instrument.point_size else "pips"
    mode = str(settings.get("sl_mode", "fixed"))
    target_mode = str(settings.get("tp_mode", "structural"))
    spread_buffer = instrument.price_distance(float(settings.get("gold_spread_buffer_pips", 2.0)), unit) if instrument.symbol == "XAUUSD" else 0.0
    fixed = instrument.price_distance(float(settings.get("fixed_stop", fixed_stop)), unit)
    stop = structural_stop - side * (float(settings.get("structural_buffer_acs", 0.25)) * row.acs + spread_buffer)
    stop_distances = {
        "fixed": fixed + spread_buffer,
        "structural": side * (row.close - stop),
        "volatility_scaled": float(settings.get("sl_multiple", 1.5)) * row.acs,
        "adr": float(settings.get("adr_stop_multiple", 1.25)) * row.adr,
    }
    risk = stop_distances[mode]
    if not isfinite(risk) or risk <= 0:
        return None
    candidates = [float(price) for price in target_levels if isfinite(price)]
    ahead = sorted({price for price in candidates if side * (price - row.close) > 0}, reverse=side < 0)
    target = (ahead[-1] if any(partial_percentages) else ahead[0]) if ahead else row.close + side * target_r * risk
    target_distances = {
        "fixed": instrument.price_distance(float(settings.get("fixed_target", fixed_stop * target_r)), unit),
        "structural": abs(target - row.close),
        "volatility_scaled": float(settings.get("tp_multiple", 3.0)) * row.acs,
        "adr": float(settings.get("adr_target_multiple", 0.75)) * row.adr,
        "risk_multiple": float(settings.get("target_r", target_r)) * risk,
        "open": None,
    }
    distance = target_distances[target_mode]
    if target_mode != "open" and (not isfinite(distance) or distance <= 0):
        return None
    break_even = str(settings.get("be_rule", "none"))
    if break_even not in ("none", "80pct_of_target", "half_target", "at_1R", "close_beyond_pivot", "after_partial"):
        raise ValueError("Unknown 2GS break-even rule.")
    return Signal(
        direction=Direction.BUY if side == 1 else Direction.SELL, strategy_name=name,
        variant=variant, sl_mode=mode, tp_mode=target_mode, stop_distance=risk,
        target_distance=distance, structural_stop_price=stop if mode == "structural" else None,
        target_r_multiple=float(settings.get("target_r", target_r)) if target_mode == "risk_multiple" else None,
        structural_target_price=target if target_mode == "structural" else None,
        target_candidates=candidates if target_mode == "structural" and any(partial_percentages) else [],
        fallback_target_r_multiples=list(fallback), break_even_rule=break_even,
        partial_exit_percentages=tuple(partial_percentages) if any(partial_percentages) or break_even != "none" else None,
        daily_pivot=row.pivot if isfinite(row.pivot) else None,
        close_exit_level=invalidation, average_candle_size=row.acs,
        use_r_fallback=target_mode == "structural" and any(partial_percentages),
        confluence_reasons=list(reasons), confluence_count=len(reasons),
        definition_parameters={"asia_rule": name, "invalidation_level": invalidation},
    )

