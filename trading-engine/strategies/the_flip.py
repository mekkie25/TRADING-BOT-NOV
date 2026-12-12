"""The Flip, the 2GS v1.1 9 EMA / VWAP Playbook setup."""

from dataclasses import dataclass
from datetime import time
from math import ceil, isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from broker.instrument_specs import get_instrument_spec
from data import bar_store
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction, Signal
from knowledge.economic_calendar import analyze_economic_calendar


MARKETS = {"US30": "NAS100", "NAS100": "US30", "XAUUSD": "DXY"}
TIMEFRAMES = ("M1", "M3", "M5")
CALENDAR_DIR = Path(__file__).resolve().parents[1] / "news_feed" / "output"


@dataclass
class FlipReplay:
    signals: dict
    ema_exits: dict
    assumptions: list


def market_lines(candles, timeframe, symbol, settings):
    data = candles.reset_index(drop=True).copy()
    data["time"] = pd.to_datetime(data["time"], utc=True)
    data["closed_at"] = data["time"] + TIMEFRAME_LENGTHS[timeframe]
    ny = data["time"].dt.tz_convert("America/New_York").dt.tz_localize(None)
    london = data["time"].dt.tz_convert("Europe/London").dt.tz_localize(None)
    local = london if symbol == "XAUUSD" else ny
    start = 480 if symbol == "XAUUSD" else 570
    data["session_day"] = local.dt.normalize()
    data["session_minute"] = local.dt.hour * 60 + local.dt.minute - start
    data["broker_day"] = (ny + pd.Timedelta(hours=7)).dt.normalize()
    anchors = {
        "daily_open": data["broker_day"],
        "session_open": (local - pd.Timedelta(minutes=start)).dt.normalize(),
        "london": (london - pd.Timedelta(hours=8)).dt.normalize(),
    }
    data["anchor"] = anchors[str(settings.get("vwap_anchor", "daily_open"))]
    length = int(settings.get("ema_length", 9))
    data["ema"] = data["close"].ewm(span=length, adjust=False, min_periods=length).mean()
    data["vwap"] = np.nan
    if "volume" in data:
        volume = pd.to_numeric(data["volume"], errors="coerce").clip(lower=0).fillna(0)
        typical = (data["high"] + data["low"] + data["close"]) / 3
        total = volume.groupby(data["anchor"]).cumsum()
        data["vwap"] = (typical * volume).groupby(data["anchor"]).cumsum() / total.where(total > 0)
    return data


def _confirmed_swings(data, timeframe, settings):
    length = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe])
    duration = pd.Timedelta(minutes=int(settings.get("structure_minutes", 15)))
    if duration < length or duration % length:
        raise ValueError("Flip structure length must be a multiple of the entry candle length.")
    structure = data.set_index("time").resample(duration).agg(
        high=("high", "max"), low=("low", "min"), count=("high", "size"),
    )
    structure = structure[structure["count"].eq(duration / length)]
    swing_bars = int(settings.get("swing_bars", 2))
    if swing_bars < 1:
        raise ValueError("Flip swing_bars must be positive.")
    for field in ("high", "low"):
        values = structure[field]
        swing = values.notna()
        for offset in range(1, swing_bars + 1):
            for shift in (offset, -offset):
                neighbor = values.shift(shift)
                expected = values.index.to_series().shift(shift) + shift * duration
                comparison = values.gt(neighbor) if field == "high" else values.lt(neighbor)
                swing &= comparison & expected.eq(values.index)
        confirmed = values.where(swing).shift(swing_bars).ffill()
        confirmed.index += duration
        data[f"swing_{field}"] = confirmed.reindex(pd.DatetimeIndex(data["closed_at"]), method="ffill").to_numpy()


def _levels(data, timeframe, settings):
    daily = data.groupby("broker_day").agg(high=("high", "max"), low=("low", "min"), close=("close", "last"))
    previous = daily.shift()
    data["pivot"] = data["broker_day"].map(previous.mean(axis=1, skipna=False))
    adr = (daily["high"] - daily["low"]).rolling(int(settings.get("adr_days", 20))).mean().shift()
    data["adr"] = data["broker_day"].map(adr)
    before_open = data["session_minute"].lt(0)
    pre_minutes = int(settings.get("presession_window", 0))
    if pre_minutes > 0:
        before_open &= data["session_minute"].ge(-pre_minutes)
    for field, operation in (("high", "max"), ("low", "min")):
        data[f"prior_{field}"] = data["broker_day"].map(previous[field])
        presession = data.loc[before_open].groupby("session_day")[field].agg(operation)
        data[f"pre_{field}"] = data["session_day"].map(presession).where(data["session_minute"].ge(0))
        seen = data[field].where(data["session_minute"].ge(0)).groupby(data["session_day"])
        data[f"session_{field}"] = getattr(seen, f"cum{operation}")()
    _confirmed_swings(data, timeframe, settings)


def _news_blocks(data, events, settings):
    blocked = pd.Series(False, index=data.index)
    if not settings.get("news_events", True):
        return blocked
    window = pd.Timedelta(minutes=float(settings.get("news_window", 3)))
    ny_day = data["closed_at"].dt.tz_convert("America/New_York").dt.date
    for event in events:
        title = event.event_name.lower()
        major = event.currency == "USD" and any(
            term in title for term in ("fomc", "non-farm", "nonfarm", "cpi", "consumer price index", "interest rate decision")
        )
        if major:
            date = (pd.Timestamp(event.event_time_utc).tz_convert("America/New_York").date()
                    if event.event_time_utc else event.local_date)
            blocked |= ny_day.eq(date)
        elif event.impact == "high" and event.event_time_utc is not None:
            blocked |= (data["closed_at"] - pd.Timestamp(event.event_time_utc)).abs().le(window)
    return blocked


def _direction(data):
    above = data["close"].gt(data["ema"]) & data["close"].gt(data["vwap"])
    below = data["close"].lt(data["ema"]) & data["close"].lt(data["vwap"])
    return pd.Series(np.select([above, below], [1, -1]), index=data.index)


def prepare_replay(candles, timeframe, symbol, parameters, *, companion=None, events=None):
    settings = dict(parameters)
    data = market_lines(candles, timeframe, symbol, settings)
    _levels(data, timeframe, settings)
    assumptions = []
    if events is None and settings.get("news_events", True):
        report = analyze_economic_calendar(
            CALENDAR_DIR, data["time"].iat[0].to_pydatetime(), pd.Timedelta(days=365).to_pytimedelta(),
        )
        events = report.events
        if not events:
            assumptions.append("The Flip: local historical news events were unavailable for this replay.")
    blocked = _news_blocks(data, events or (), settings)
    width = TIMEFRAME_LENGTHS[timeframe].total_seconds() / 60
    hold = int(settings.get("cross_hold_min", 0))
    minimum = int(settings.get("min_checks", 4))
    if hold not in (0, 15, 30) or minimum not in (3, 4):
        raise ValueError("Flip holds are 0, 15 or 30 minutes and checks are 3 or 4.")

    ranges = data["high"] - data["low"]
    bodies = data["close"] - data["open"]
    acs = ranges.shift().rolling(int(settings.get("acs_lookback", 20))).mean()
    volume = ranges.gt(0) & ranges.ge(acs * float(settings.get("volume_range_multiple", 1.5))) & bodies.abs().ge(
        ranges * float(settings.get("volume_body_fraction", 0.6))
    )
    gap = data["ema"] - data["vwap"]
    same_anchor = data["anchor"].eq(data["anchor"].shift())
    upward = same_anchor & gap.gt(0) & gap.shift().le(0)
    downward = same_anchor & gap.lt(0) & gap.shift().ge(0)
    crosses = upward | downward
    flat_bars = max(1, ceil(int(settings.get("flat_ema_min", 15)) / width))
    tangled = max(1, ceil(int(settings.get("tangled_window_min", 60)) / width))
    wick_fraction = float(settings.get("chop_wick_fraction", 0.3))
    wick_bars = int(settings.get("chop_wick_bars", 3))
    both_wicks = (
        (data["high"] - data[["open", "close"]].max(axis=1)).ge(ranges * wick_fraction)
        & (data[["open", "close"]].min(axis=1) - data["low"]).ge(ranges * wick_fraction)
    )
    chop = (
        data["ema"].diff(flat_bars).abs().lt(acs * float(settings.get("ema_flat_k", 0.25)))
        | crosses.rolling(tangled, min_periods=1).sum().ge(int(settings.get("tangled_crosses", 6)))
        | both_wicks.rolling(wick_bars).sum().ge(wick_bars)
    )
    closed_minute = data["session_minute"] + width
    session = (
        closed_minute.ge(int(settings.get("entry_delay_min", 30)))
        & closed_minute.lt(int(settings.get("entry_window_min", 90)))
        & data["session_day"].dt.day_of_week.lt(5)
    )
    if symbol == "XAUUSD" and not settings.get("gold_london", True):
        session &= False
    if settings.get("skip_us_lunch", True):
        ny_time = data["closed_at"].dt.tz_convert("America/New_York").dt.time
        session &= ~ny_time.between(time(12), time(13, 30), inclusive="left")

    wider = pd.Series(0, index=data.index)
    if companion is not None and not companion.empty:
        peer = market_lines(companion, timeframe, symbol, settings)
        wider = data["closed_at"].map(pd.Series(_direction(peer).to_numpy(), index=peer["closed_at"])).fillna(0)
        if symbol == "XAUUSD":
            wider = -wider
    else:
        assumptions.append(f"The Flip: {MARKETS[symbol]} input unavailable for the wider-market check.")

    bearish_exit = data["open"].gt(data["ema"].shift()) & data["close"].lt(data["ema"])
    bullish_exit = data["open"].lt(data["ema"].shift()) & data["close"].gt(data["ema"])
    exits = {
        stamp.to_pydatetime(): direction
        for mask, direction in ((bearish_exit, Direction.BUY), (bullish_exit, Direction.SELL))
        for stamp in data.loc[mask, "closed_at"]
    }
    entries = {}
    side_of_lines = _direction(data)
    vwap_slope = data["vwap"].diff()
    ema_slope = data["ema"].diff()
    far = gap.abs().gt(acs * float(settings.get("far_gap_k", 3.0)))
    flat_vwap = vwap_slope.shift().abs().le(acs * float(settings.get("vwap_flat_k", 0.1)))
    confirm_bars = max(1, ceil((hold + int(settings.get("confirm_window_min", 15))) / width))
    for side, cross, direction in ((1, upward, Direction.BUY), (-1, downward, Direction.SELL)):
        turning = (side * vwap_slope).gt(0) & (side * vwap_slope.shift()).le(0)
        curl = (side * ema_slope).gt(0) & (side * ema_slope.diff()).gt(0)
        core = cross & volume & (side * bodies).gt(0) & (flat_vwap | turning) & curl
        for setup in data.index[core & session]:
            first_close = None
            for index in range(setup, min(len(data), setup + confirm_bars + 1)):
                if (not session.iat[index] or not same_anchor.iat[index] or chop.iat[index]
                        or blocked.iat[index] or far.iat[index] or (index > setup and crosses.iat[index])):
                    break
                if index > setup and data["time"].iat[index] - data["time"].iat[index - 1] != TIMEFRAME_LENGTHS[timeframe]:
                    break
                if side_of_lines.iat[index] != side:
                    if first_close is not None or side_of_lines.iat[index] == -side:
                        break
                    continue
                if first_close is None:
                    first_close = index
                if (index - first_close) * width < hold:
                    continue
                row = data.iloc[index]
                setup_bar = data.iloc[setup]
                distance = acs.iat[setup] * float(settings.get("location_acs", 1.0))
                location = any(
                    pd.notna(setup_bar[level])
                    and setup_bar["low"] - distance <= setup_bar[level] <= setup_bar["high"] + distance
                    for level in ("prior_high", "prior_low", "pre_high", "pre_low", "pivot")
                )
                checks = ["Hold", "Volume"]
                if location:
                    checks.append("Location")
                if wider.iat[index] == side:
                    checks.append("Wider market")
                if len(checks) >= minimum:
                    signal = _signal(row, direction, side, symbol, acs.iat[index], checks, settings)
                    if signal is not None:
                        entries[row["closed_at"].to_pydatetime()] = signal
                break
    return FlipReplay(entries, exits, assumptions)


def _signal(row, direction, side, symbol, acs, checks, settings):
    mode = str(settings.get("flip_stop", "swing"))
    if mode == "swing":
        invalidation = row["swing_low" if side == 1 else "swing_high"]
    elif mode == "both_lines":
        invalidation = min(row["ema"], row["vwap"]) if side == 1 else max(row["ema"], row["vwap"])
    else:
        raise ValueError("Unknown Flip structural stop.")
    instrument = get_instrument_spec(symbol)
    unit = "pips" if symbol == "XAUUSD" else "points"
    gold_buffer = instrument.price_distance(float(settings.get("gold_spread_buffer_pips", 2.0)), unit) if symbol == "XAUUSD" else 0.0
    stop = invalidation - side * (acs * float(settings.get("structural_buffer_acs", 0.25)) + gold_buffer)
    suffix = "high" if side == 1 else "low"
    levels = sorted({
        float(row[f"{prefix}_{suffix}"])
        for prefix in ("prior", "pre", "session")
        if side * (row[f"{prefix}_{suffix}"] - row["close"]) > 0
    }, reverse=side == -1)
    stop_mode = str(settings.get("sl_mode", "structural"))
    target_mode = str(settings.get("tp_mode", "structural"))
    stops = {
        "structural": side * (row["close"] - stop),
        "volatility_scaled": float(settings.get("sl_multiple", 1.5)) * acs + gold_buffer,
        "fixed": instrument.price_distance(float(settings.get("fixed_stop", 50.0)), unit) + gold_buffer,
        "adr": float(settings.get("adr_stop_multiple", 1.25)) * row["adr"] + gold_buffer,
    }
    targets = {
        "structural": side * (levels[0] - row["close"]) if levels else 0,
        "volatility_scaled": float(settings.get("tp_multiple", 3.0)) * acs,
        "fixed": instrument.price_distance(float(settings.get("fixed_target", 100.0)), unit),
        "adr": float(settings.get("adr_target_multiple", 0.75)) * row["adr"],
    }
    stop_distance, target_distance = stops[stop_mode], targets[target_mode]
    if not all(isfinite(distance) and distance > 0 for distance in (stop_distance, target_distance)):
        return None
    partial = float(settings.get("partial_pct", 50.0))
    if not 0 <= partial < 100:
        raise ValueError("Flip partial_pct must be at least zero and below 100.")
    break_even = str(settings.get("be_rule", "after_partial"))
    if break_even not in ('none', '80pct_of_target', 'at_1R', 'close_beyond_pivot', 'after_partial'):
        raise ValueError("Unknown Flip break-even rule.")
    return Signal(
        direction=direction, strategy_name="the_flip", variant="2gs_v1_1",
        session="London" if symbol == "XAUUSD" else "New York",
        sl_mode=stop_mode, tp_mode=target_mode, stop_distance=stop_distance, target_distance=target_distance,
        structural_stop_price=stop if stop_mode == "structural" else None,
        structural_target_price=levels[0] if target_mode == "structural" else None,
        target_candidates=levels if target_mode == "structural" else [],
        average_candle_size=acs, confluence_count=len(checks), confluence_reasons=checks,
        partial_exit_percentages=(partial, 0), break_even_rule=break_even,
        daily_pivot=float(row["pivot"]) if pd.notna(row["pivot"]) else None,
        trail_after_first_target=partial > 0,
    )


class FlipStrategy:
    name = "the_flip"
    variant = "2gs_v1_1"
    needs_candles = False

    def __init__(self, timeframe, symbols):
        if timeframe not in TIMEFRAMES:
            raise ValueError("The Flip supports M1, M3, and M5 candles.")
        self.timeframe = timeframe
        self.symbols = symbols
        self.parameters = {}
        self.replay = FlipReplay({}, {}, [])

    def prepare(self, candles):
        symbol = self.symbols[0]
        if symbol not in MARKETS:
            raise ValueError("The Flip is configured for Gold, NAS100, and US30.")
        first = pd.Timestamp(candles["time"].iloc[0])
        last = pd.Timestamp(candles["time"].iloc[-1])
        companion = bar_store.load_candles(MARKETS[symbol], self.timeframe, start=first - pd.Timedelta(days=2), end=last)
        self.replay = prepare_replay(candles, self.timeframe, symbol, self.parameters, companion=companion)

    def on_bar(self, context):
        return self.replay.signals.get(context.current_time)

    def close_exit(self, timestamp, direction):
        return self.replay.ema_exits.get(timestamp) == direction


def playbook_inputs(candles, timeframe, symbol, settings, events):
    data = market_lines(candles, timeframe, symbol, settings)
    _levels(data, timeframe, settings)
    ranges = data["high"] - data["low"]
    data["acs"] = ranges.shift().rolling(int(settings.get("acs_lookback", 20))).mean()
    data["pdh"], data["pdl"] = data["prior_high"], data["prior_low"]
    data["r1"], data["s1"] = 2 * data["pivot"] - data["pdl"], 2 * data["pivot"] - data["pdh"]
    data["ema_slope"] = data["ema"].diff()
    data["vwap_slope"] = data["vwap"].diff().where(data["anchor"].eq(data["anchor"].shift()))
    width = TIMEFRAME_LENGTHS[timeframe].total_seconds() / 60
    trend_bars = max(1, ceil(int(settings.get("flat_ema_min", 15)) / width))
    data["ema_change"] = data["ema"].diff(trend_bars)
    data["vwap_change"] = data["vwap"].diff(trend_bars).where(data["anchor"].eq(data["anchor"].shift(trend_bars)))
    threshold = data["acs"] * float(settings.get("ema_flat_k", 0.25))
    data["trend"] = np.select(
        [data["ema_change"].ge(threshold) & data["vwap_change"].gt(0),
         data["ema_change"].le(-threshold) & data["vwap_change"].lt(0)],
        [1, -1],
    )
    gap = data["ema"] - data["vwap"]
    data["far"] = gap.abs().gt(data["acs"] * float(settings.get("far_gap_k", 3.0)))
    wick_fraction = float(settings.get("chop_wick_fraction", 0.3))
    wick_bars = int(settings.get("chop_wick_bars", 3))
    both_wicks = (
        ranges.gt(0)
        & (data["high"] - data[["open", "close"]].max(axis=1)).ge(ranges * wick_fraction)
        & (data[["open", "close"]].min(axis=1) - data["low"]).ge(ranges * wick_fraction)
    )
    crosses = (gap.gt(0) & gap.shift().le(0)) | (gap.lt(0) & gap.shift().ge(0))
    tangled = max(1, ceil(int(settings.get("tangled_window_min", 60)) / width))
    data["playbook_chop"] = (
        data["ema_change"].abs().lt(threshold)
        | both_wicks.rolling(wick_bars).sum().ge(wick_bars)
        | crosses.rolling(tangled, min_periods=1).sum().ge(int(settings.get("tangled_crosses", 6)))
    )
    assumptions = []
    if events is None and settings.get("news_events", True) and not data.empty:
        events = analyze_economic_calendar(
            CALENDAR_DIR, data["time"].iat[0].to_pydatetime(), pd.Timedelta(days=365).to_pytimedelta(),
        ).events
        if not events:
            assumptions.append("2GS Playbook: local historical news events were unavailable.")
    data["news_blocked"] = _news_blocks(data, events or (), settings)
    data["entry_allowed"] = (
        ~data["news_blocked"]
        & data["session_minute"].ge(0)
        & data["session_day"].dt.day_of_week.lt(5)
    )
    if symbol == "XAUUSD" and not settings.get("gold_london", True):
        data["entry_allowed"] = False
    if settings.get("skip_us_lunch", True):
        ny_time = data["closed_at"].dt.tz_convert("America/New_York").dt.time
        data["entry_allowed"] &= ~ny_time.between(time(12), time(13, 30), inclusive="left")
    return data, assumptions


class PlaybookStrategy(FlipStrategy):
    def __init__(self, name, timeframe, symbols, prepare_replay):
        super().__init__(timeframe, symbols)
        self.name = name
        self.prepare_replay = prepare_replay

    def prepare(self, candles):
        self.replay = self.prepare_replay(candles, self.timeframe, self.symbols[0], self.parameters)

