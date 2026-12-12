"""Observe consolidations and what happens after price leaves them."""

from collections import deque
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Literal

import numpy as np
import pandas as pd

from data.timeframes import TIMEFRAME_LENGTHS


BoundaryMethod = Literal["wick_extremes", "trimmed_wicks", "body_extremes", "median_band"]
Direction = Literal["bullish", "bearish"]


@dataclass(frozen=True)
class ConsolidationConfig:
    range_candles: tuple[int, ...] = (6, 12, 24, 48)
    boundary_method: BoundaryMethod = "trimmed_wicks"
    trim_wicks_per_side: int = 1
    median_band_multiple: float = 1.5
    candle_size_lookback: int = 20
    candle_size_method: Literal["mean", "median"] = "median"
    max_width_multiple: float = 5.0
    max_close_efficiency: float = 0.60
    min_inside_fraction: float = 0.90
    edge_contact_multiple: float = 0.40
    include_sloping: bool = True
    min_edge_move_multiple: float = 0.50
    max_range_age_candles: int = 24
    break_buffer_multiple: float = 0.10
    failure_buffer_multiple: float = 0.0
    retest_near_multiple: float = 0.25
    retest_through_multiple: float = 0.25
    max_retest_candles: int = 12
    max_confirmation_candles: int = 12
    retest_reference: Literal["breakout_level", "projected_edge"] = "breakout_level"
    confirmation_reference: Literal["retest_area", "breakout_wick", "both"] = "retest_area"
    pause_candles: int = 2
    pause_max_width_multiple: float = 2.0

    def __post_init__(self):
        if not self.range_candles or len(set(self.range_candles)) != len(self.range_candles):
            raise ValueError("Supply one or more distinct range candle counts.")
        counts = (
            ("Range candle counts", self.range_candles, 6),
            ("Lookback and expiry candle counts", (
                self.candle_size_lookback, self.max_range_age_candles,
                self.max_retest_candles, self.max_confirmation_candles,
            ), 1),
            ("Pause candles", (self.pause_candles,), 2),
            ("Trimmed wicks", (self.trim_wicks_per_side,), 0),
        )
        for label, values, minimum in counts:
            if any(type(value) is not int or value < minimum for value in values):
                raise ValueError(f"{label} must be whole numbers of at least {minimum}.")
        if self.boundary_method not in ("wick_extremes", "trimmed_wicks", "body_extremes", "median_band"):
            raise ValueError("Unknown range boundary method.")
        if self.boundary_method == "trimmed_wicks" and self.trim_wicks_per_side >= min(self.range_candles) // 3:
            raise ValueError("The wick trim must leave prices in each end of the range.")
        if self.candle_size_method not in ("mean", "median"):
            raise ValueError("Candle size method must be mean or median.")
        if self.retest_reference not in ("breakout_level", "projected_edge"):
            raise ValueError("Unknown retest reference.")
        if self.confirmation_reference not in ("retest_area", "breakout_wick", "both"):
            raise ValueError("Unknown confirmation reference.")
        multiples = (
            self.median_band_multiple, self.max_width_multiple, self.edge_contact_multiple,
            self.min_edge_move_multiple, self.break_buffer_multiple, self.failure_buffer_multiple,
            self.retest_near_multiple, self.retest_through_multiple, self.pause_max_width_multiple,
        )
        if any(not np.isfinite(value) or value < 0 for value in multiples):
            raise ValueError("Price multiples must be finite and non-negative.")
        if not 0 < self.min_inside_fraction <= 1 or not 0 < self.max_close_efficiency <= 1:
            raise ValueError("Range fractions must be greater than zero and at most one.")


@dataclass(frozen=True)
class ConsolidationRange:
    boundary_method: BoundaryMethod
    shape: str
    candle_count: int
    started_at: pd.Timestamp
    formed_at: pd.Timestamp
    lower: float
    upper: float
    lower_change_per_candle: float
    upper_change_per_candle: float
    typical_candle_range: float

    def edges(self, candles_after_formation: int) -> tuple[float, float]:
        return (
            self.lower + candles_after_formation * self.lower_change_per_candle,
            self.upper + candles_after_formation * self.upper_change_per_candle,
        )


@dataclass(frozen=True)
class RangeObservation:
    range: ConsolidationRange
    status: str
    updated_at: pd.Timestamp
    direction: Direction | None = None
    last_upper_sweep_at: pd.Timestamp | None = None
    last_lower_sweep_at: pd.Timestamp | None = None
    breakout_at: pd.Timestamp | None = None
    breakout_level: float | None = None
    breakout_close: float | None = None
    breakout_wick: float | None = None
    pause_started_at: pd.Timestamp | None = None
    pause_detected_at: pd.Timestamp | None = None
    pause_last_candle_at: pd.Timestamp | None = None
    pause_candle_count: int = 0
    pause_lower: float | None = None
    pause_upper: float | None = None
    retest_at: pd.Timestamp | None = None
    retest_level: float | None = None
    retest_type: str | None = None
    retest_distance: float | None = None
    retest_area_lower: float | None = None
    retest_area_upper: float | None = None
    confirmed_at: pd.Timestamp | None = None


@dataclass(frozen=True)
class ConsolidationReport:
    timeframe: str
    as_of: pd.Timestamp
    latest_candle_closed_at: pd.Timestamp | None
    config: ConsolidationConfig
    status: Literal["observed", "warming_up"]
    active_ranges: tuple[RangeObservation, ...] = ()
    recent_breakouts: tuple[RangeObservation, ...] = ()


def _envelope(lower, upper, closes, config):
    if config.boundary_method == "median_band":
        center = np.median(closes)
        half_width = config.median_band_multiple * np.median(upper - lower)
        return center - half_width, center + half_width
    trim = config.trim_wicks_per_side if config.boundary_method == "trimmed_wicks" else 0
    return np.partition(lower, trim)[trim], np.partition(upper, len(upper) - trim - 1)[-trim - 1]


def _sloping_shape(lower_move, upper_move, min_move):
    if max(abs(lower_move), abs(upper_move)) <= min_move:
        return None
    if lower_move - upper_move < min_move:
        if abs(lower_move - upper_move) < min_move:
            return "rising_channel" if lower_move + upper_move > 0 else "falling_channel"
        return None
    if abs(upper_move) <= min_move:
        return "ascending_triangle"
    if abs(lower_move) <= min_move:
        return "descending_triangle"
    if lower_move > 0 > upper_move:
        return "symmetrical_triangle"
    return "rising_wedge" if lower_move > 0 else "falling_wedge"


def _find_ranges(prices, times, duration, count, typical_range, config, flat, sloping):
    opens, highs, lows, closes = prices.T
    travel = np.abs(np.diff(closes)).sum()
    if typical_range <= 0 or abs(closes[-1] - closes[0]) > config.max_close_efficiency * travel:
        return
    if config.boundary_method == "body_extremes":
        lows, highs = np.minimum(opens, closes), np.maximum(opens, closes)

    positions = np.arange(1 - count, 1)
    fits = []
    if flat:
        fits.append(("rectangle", 0.0, 0.0))
    if sloping and config.boundary_method != "median_band":
        third = count // 3
        start_low, start_high = _envelope(lows[:third], highs[:third], closes[:third], config)
        end_low, end_high = _envelope(lows[-third:], highs[-third:], closes[-third:], config)
        lower_move, upper_move = end_low - start_low, end_high - start_high
        shape = _sloping_shape(lower_move, upper_move, config.min_edge_move_multiple * typical_range)
        if shape is not None:
            fits.append((shape, lower_move / (count - third), upper_move / (count - third)))

    for shape, lower_slope, upper_slope in fits:
        lower_offset, upper_offset = positions * lower_slope, positions * upper_slope
        lower, upper = _envelope(lows - lower_offset, highs - upper_offset, closes, config)
        floor, ceiling = lower + lower_offset, upper + upper_offset
        widths = ceiling - floor
        if widths.min() <= 0 or widths.max() > config.max_width_multiple * typical_range:
            continue
        if np.mean((closes >= floor) & (closes <= ceiling)) < config.min_inside_fraction:
            continue
        tolerance = config.edge_contact_multiple * typical_range
        # Count separate visits close to each edge, including a rejected wick past it.
        lower_visits = np.flatnonzero((lows <= floor + tolerance) & (closes >= floor))
        upper_visits = np.flatnonzero((highs >= ceiling - tolerance) & (closes <= ceiling))
        minimum_span = max(2, count // 4)
        if any(len(visits) < 2 or visits[-1] - visits[0] < minimum_span for visits in (lower_visits, upper_visits)):
            continue
        if not lower <= closes[-1] <= upper:
            continue
        yield ConsolidationRange(
            config.boundary_method, shape, count, times[0], times[-1] + duration,
            float(lower), float(upper), float(lower_slope), float(upper_slope), typical_range,
        )


def _record_pause(pattern, index, time, duration, prices, bars_from_break, config):
    size = pattern.range.typical_candle_range
    max_width = config.pause_max_width_multiple * size
    if pattern.pause_detected_at is not None:
        if time - pattern.pause_last_candle_at != duration:
            return pattern
        _, high, low, _ = prices[index]
        _, prior_high, prior_low, _ = prices[index - 1]
        pause_low = min(pattern.pause_lower, float(low))
        pause_high = max(pattern.pause_upper, float(high))
        if min(high, prior_high) >= max(low, prior_low) and pause_high - pause_low <= max_width:
            return replace(pattern, updated_at=time, pause_last_candle_at=time,
                           pause_candle_count=pattern.pause_candle_count + 1,
                           pause_lower=pause_low, pause_upper=pause_high)
        return pattern
    if bars_from_break < config.pause_candles:
        return pattern
    recent = prices[index + 1 - config.pause_candles:index + 1]
    pause_low, pause_high = float(recent[:, 2].min()), float(recent[:, 1].max())
    overlaps = np.minimum(recent[1:, 1], recent[:-1, 1]) >= np.maximum(recent[1:, 2], recent[:-1, 2])
    if not overlaps.all() or pause_high - pause_low > max_width:
        return pattern
    return replace(pattern, updated_at=time, pause_detected_at=time, pause_last_candle_at=time,
                   pause_started_at=time - (config.pause_candles - 1) * duration,
                   pause_candle_count=config.pause_candles, pause_lower=pause_low, pause_upper=pause_high)


def _advance_range(observation, index, time, duration, prices, config, gap):
    formed_index, pattern = observation
    bounds = pattern.range
    age = index - formed_index
    lower, upper = bounds.edges(age)
    _, high, low, close = prices[index]
    size = bounds.typical_candle_range

    if gap:
        return replace(pattern, status="expired", updated_at=time)
    if pattern.breakout_at is None:
        if age > config.max_range_age_candles or lower >= upper:
            return replace(pattern, status="expired", updated_at=time)
        buffer = config.break_buffer_multiple * size
        if close > upper + buffer:
            return replace(pattern, status="awaiting_retest", updated_at=time, direction="bullish",
                           breakout_at=time, breakout_level=upper, breakout_wick=float(high), breakout_close=float(close))
        if close < lower - buffer:
            return replace(pattern, status="awaiting_retest", updated_at=time, direction="bearish",
                           breakout_at=time, breakout_level=lower, breakout_wick=float(low), breakout_close=float(close))
        if lower <= close <= upper and (high > upper + buffer or low < lower - buffer):
            return replace(pattern, updated_at=time,
                           last_upper_sweep_at=time if high > upper + buffer else pattern.last_upper_sweep_at,
                           last_lower_sweep_at=time if low < lower - buffer else pattern.last_lower_sweep_at)
        return pattern

    side = 1 if pattern.direction == "bullish" else -1
    level = pattern.breakout_level
    if config.retest_reference == "projected_edge":
        if lower >= upper:
            return replace(pattern, status="expired", updated_at=time)
        level = upper if side == 1 else lower
    if pattern.retest_at is None:
        bars_from_break = (time - pattern.breakout_at) // duration
        if bars_from_break > config.max_retest_candles:
            return replace(pattern, status="expired", updated_at=time)
    elif (time - pattern.retest_at) // duration > config.max_confirmation_candles:
        return replace(pattern, status="expired", updated_at=time)
    if side * (close - level) < -config.failure_buffer_multiple * size:
        return replace(pattern, status="failed", updated_at=time)

    if pattern.retest_at is None:
        distance = float(side * ((low if side == 1 else high) - level))
        epsilon = np.spacing(level) * 2
        if (
            -config.retest_through_multiple * size - epsilon <= distance <= config.retest_near_multiple * size + epsilon
            and side * (close - level) >= 0
        ):
            retest_type = "near" if distance > epsilon else "through" if distance < -epsilon else "touch"
            return replace(pattern, status="retested", updated_at=time, retest_at=time,
                           retest_level=level, retest_distance=distance, retest_type=retest_type,
                           retest_area_lower=float(low), retest_area_upper=float(high))
        return _record_pause(pattern, index, time, duration, prices, bars_from_break, config)

    retest_edge = pattern.retest_area_upper if side == 1 else pattern.retest_area_lower
    confirmation_level = side * retest_edge
    if config.confirmation_reference == "breakout_wick":
        confirmation_level = side * pattern.breakout_wick
    if config.confirmation_reference == "both":
        confirmation_level = max(confirmation_level, side * pattern.breakout_wick)
    if side * close > max(confirmation_level, side * level):
        return replace(pattern, status="confirmed", updated_at=time, confirmed_at=time)
    return replace(pattern, updated_at=time, retest_area_lower=min(pattern.retest_area_lower, float(low)),
                   retest_area_upper=max(pattern.retest_area_upper, float(high)))


def analyze_consolidations(
    candles: pd.DataFrame,
    timeframe: str,
    as_of: datetime,
    config: ConsolidationConfig = ConsolidationConfig(),
    *,
    observation_candles: int | None = None,
    recent_limit: int = 30,
) -> ConsolidationReport:
    """Scan closed candles in order, using only data available at each close.

    Pass an observation candle limit for a rolling snapshot, or scan all
    supplied history for research. Recent breakouts include terminal outcomes.
    """
    if timeframe not in TIMEFRAME_LENGTHS:
        raise ValueError(f"Unsupported timeframe: {timeframe}.")
    if pd.isna(as_of) or as_of.tzinfo is None or as_of.utcoffset() != timedelta(0):
        raise ValueError("as_of must be timezone-aware UTC.")
    if observation_candles is not None and (type(observation_candles) is not int or observation_candles < 1):
        raise ValueError("observation_candles must be a positive whole number.")
    if type(recent_limit) is not int or recent_limit < 0:
        raise ValueError("recent_limit must be a non-negative whole number.")

    as_of = pd.Timestamp(as_of)
    duration = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe])
    if candles.empty:
        return ConsolidationReport(timeframe, as_of, None, config, "warming_up")
    columns = ["open", "high", "low", "close"]
    if not {"time", *columns}.issubset(candles.columns):
        raise ValueError("Candles must supply time and OHLC columns.")
    times = pd.DatetimeIndex(candles["time"])
    if times.tz is None or times.hasnans or not times.tz_localize(None).equals(times.tz_convert(None)):
        raise ValueError("Candle times must be valid and in UTC.")
    if not times.is_unique or not times.is_monotonic_increasing:
        raise ValueError("Candle times must be unique and chronological.")
    closed_count = times.searchsorted(as_of - duration, side="right")
    if not closed_count:
        return ConsolidationReport(timeframe, as_of, None, config, "warming_up")
    first = 0
    observe_from = 0
    if observation_candles is not None:
        history = max(max(config.range_candles), config.candle_size_lookback) - 1
        observe_from = max(0, closed_count - observation_candles)
        first = max(0, observe_from - history)
    times = times[first:closed_count]
    prices = candles.iloc[first:closed_count][columns].to_numpy(dtype=float)
    opens, highs, lows, closes = prices.T
    if not np.isfinite(prices).all() or (prices <= 0).any():
        raise ValueError("Candle prices must be positive and finite.")
    if (highs < np.maximum(opens, closes)).any() or (lows > np.minimum(opens, closes)).any():
        raise ValueError("Candle OHLC prices are inconsistent.")
    if len(times) < min(config.range_candles):
        return ConsolidationReport(timeframe, as_of, times[-1] + duration, config, "warming_up")

    gaps = np.r_[False, (times[1:] - times[:-1]) != duration]
    candle_ranges = highs - lows
    candle_size = np.median if config.candle_size_method == "median" else np.mean
    active = {}
    recent = deque(maxlen=recent_limit)
    segment_start = 0
    for index, opened_at in enumerate(times):
        closed_at = opened_at + duration
        gap = gaps[index]
        if gap:
            segment_start = index
        for key, observation in list(active.items()):
            pattern = _advance_range(observation, index, closed_at, duration, prices, config, gap)
            if pattern.status in ("expired", "failed", "confirmed"):
                if pattern.breakout_at is not None and index + first >= observe_from:
                    recent.append(pattern)
                del active[key]
            else:
                active[key] = (observation[0], pattern)

        typical_range = None
        for count in config.range_candles:
            start = index + 1 - count
            if start < segment_start:
                continue
            flat = (count, False) not in active
            sloping = config.include_sloping and (count, True) not in active
            if not flat and not sloping:
                continue
            if typical_range is None:
                scale_start = max(segment_start, index + 1 - config.candle_size_lookback)
                typical_range = float(candle_size(candle_ranges[scale_start:index + 1]))
            for price_range in _find_ranges(
                prices[start:index + 1], times[start:index + 1], duration, count, typical_range, config, flat, sloping,
            ):
                key = (count, price_range.shape != "rectangle")
                active[key] = (index, RangeObservation(price_range, "consolidating", closed_at))

    return ConsolidationReport(timeframe, as_of, times[-1] + duration, config, "observed",
                               tuple(pattern for _, pattern in active.values()), tuple(recent))
