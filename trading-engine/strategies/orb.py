"""Opening-range breakout and Pre-ORB configurations (spec Section 3.4).

The box is the opening range of the chosen session. A candle that closes
outside the box starts the trade (no retest needed). This module only reports
a signal; it never places orders.

What lives here (Section 3.4):
  * Box length variants (30m, 15m, 5m, 2m, Pre-ORB 15m).
  * Breakout close above or below the box, optionally needing two closes.
  * Stop just beyond the opposite box edge (structural stop).
  * Kill rule helper: breakout_killed().
  * Two-bullet rule: the caller says which bullet this is.
  * Optional range cap: a wide box is for the Intra-Range fade (3.10) instead.

What is NOT here, on purpose:
  * SuperTrend stop and trailing exit: the spec leaves the ATR period open
    ([GAP]) and trailing belongs to trade management (Step 5).
  * Max two trades and stop-for-the-day: risk and trade-limit rules (Step 3).
"""

from math import ceil, isfinite
from typing import Dict, Optional, Tuple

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


VARIANTS = {"orb_30m": 30, "orb_15m": 15, "orb_5m": 5, "orb_2m": 2, "pre_orb_15m": 15}


def _check_variant(variant: str) -> None:
    if variant not in VARIANTS:
        raise ValueError(f"Unknown ORB variant: {variant}.")


def _box(
    candles: pd.DataFrame,
    timeframe: str,
    facts: MarketFacts,
    variant: str,
    settings: Dict[str, object],
) -> Optional[Tuple[float, float]]:
    duration = int(settings.get("range_minutes", VARIANTS[variant]))
    return opening_range(
        candles,
        timeframe,
        facts.current_time,
        resolve_opening_session(settings, facts),
        duration,
    )


def _whole_number(settings: Dict[str, object], key: str, default: int) -> int:
    value = settings.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{key} must be a whole number of 1 or more.")
    return value


def evaluate(
    candles: pd.DataFrame,
    timeframe: str,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Optional[Dict[str, object]] = None,
    variant: str = "orb_15m",
) -> Optional[Signal]:
    _check_variant(variant)
    settings = parameters or {}

    # Two-bullet rule (spec 3.4 item 5). The caller tracks the trades.
    bullet_number = _whole_number(settings, "bullet_number", 1)
    first_direction = settings.get("first_trade_direction")
    if bullet_number == 2 and not isinstance(first_direction, Direction):
        raise ValueError(
            "bullet_number 2 needs first_trade_direction (Direction.BUY or Direction.SELL)."
        )
    if bullet_number > 2:
        return None

    confirmation = _whole_number(settings, "confirmation_candles", 1)

    levels = _box(candles, timeframe, facts, variant, settings)
    if levels is None:
        return None
    range_high, range_low = levels

    # Optional range cap. A wide box is the Intra-Range fade (3.10) instead.
    max_range = settings.get("max_range")
    if max_range is not None:
        unit = str(settings.get("max_range_unit", instrument_default_distance_unit(instrument_spec)))
        cap = instrument_spec.price_distance(float(max_range), unit)  # type: ignore[arg-type]
        if (range_high - range_low) >= cap:
            return None

    if len(candles) < confirmation + 1:
        return None
    recent_closes = candles["close"].iloc[-confirmation:]
    close_before = float(candles.iloc[-(confirmation + 1)]["close"])

    if bool((recent_closes > range_high).all()) and close_before <= range_high:
        direction = Direction.BUY
        stop = range_low
        target = None
    elif bool((recent_closes < range_low).all()) and close_before >= range_low:
        direction = Direction.SELL
        stop = range_high
        target = None
    else:
        return None

    # Bullet two is only taken on a breakout to the opposite side.
    if bullet_number == 2 and direction == first_direction:
        return None

    return make_signal(
        name="orb",
        variant=variant,
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=parameters,
        structural_stop_price=stop,
        structural_target_price=target,
        default_stop=40,
        default_target=120,
        default_distance_unit=instrument_default_distance_unit(instrument_spec),
    )


def breakout_killed(
    candles: pd.DataFrame,
    timeframe: str,
    facts: MarketFacts,
    direction: Direction,
    parameters: Optional[Dict[str, object]] = None,
    variant: str = "orb_15m",
) -> bool:
    """Kill rule (spec 3.4 item 4): True if the latest candle closed back inside the box.

    The simulator or trade manager calls this after the trade is open.
    """
    _check_variant(variant)
    if direction not in (Direction.BUY, Direction.SELL):
        raise ValueError("direction must be Direction.BUY or Direction.SELL.")
    if len(candles) == 0:
        return False
    levels = _box(candles, timeframe, facts, variant, parameters or {})
    if levels is None:
        return False
    range_high, range_low = levels
    last_close = float(candles.iloc[-1]["close"])
    if direction == Direction.BUY:
        return last_close <= range_high
    return last_close >= range_low


TWO_GS_VARIANTS = {"pre_market_30m": 30, "pre_market_15m": 15, "pre_market_5m": 5, "dax_vwap_15m": 15}


def supertrend(candles, length, factor):
    if length < 1 or not isfinite(factor) or factor <= 0:
        raise ValueError("SuperTrend requires a positive ATR period and factor.")
    previous_close = candles["close"].shift()
    true_range = pd.concat([
        candles["high"] - candles["low"],
        (candles["high"] - previous_close).abs(),
        (candles["low"] - previous_close).abs(),
    ], axis=1).max(axis=1)
    atr = true_range.copy()
    atr.iloc[:length - 1] = float("nan")
    if len(atr) >= length:
        atr.iloc[length - 1] = true_range.iloc[:length].mean()
    atr = atr.ewm(alpha=1 / length, adjust=False).mean()
    midpoint = (candles["high"] + candles["low"]) / 2
    upper = (midpoint + factor * atr).to_numpy(copy=True)
    lower = (midpoint - factor * atr).to_numpy(copy=True)
    closes = candles["close"].to_numpy()
    trail = pd.Series(float("nan"), index=candles.index)
    direction = -1
    for index in range(length - 1, len(candles)):
        if index > length - 1:
            if closes[index - 1] <= upper[index - 1]:
                upper[index] = min(upper[index], upper[index - 1])
            if closes[index - 1] >= lower[index - 1]:
                lower[index] = max(lower[index], lower[index - 1])
            if direction == -1 and closes[index] > upper[index]:
                direction = 1
            elif direction == 1 and closes[index] < lower[index]:
                direction = -1
        trail.iat[index] = lower[index] if direction == 1 else upper[index]
    return trail


class PreMarketOrb:
    name = "two_gs_pre_market_orb"
    needs_candles = False

    def __init__(self, timeframe, symbols, variant):
        self.timeframe, self.symbols, self.variant = timeframe, symbols, variant
        self.parameters = {}
        self.signals = {}
        self.stops = {}
        self.kills = {}
        self.replay = None

    def prepare(self, candles):
        from broker.instrument_specs import get_instrument_spec
        from data.timeframes import TIMEFRAME_LENGTHS
        from strategies.the_flip import FlipReplay, playbook_inputs
        from strategies.two_gs_asia import asia_signal

        settings = {"sl_mode": "structural", "tp_mode": "open", **self.parameters}
        symbol = self.symbols[0]
        instrument = get_instrument_spec(symbol)
        dax_vwap = self.variant == "dax_vwap_15m"
        if dax_vwap:
            if symbol != "DAX":
                raise ValueError("The VWAP ORB variant is for DAX.")
            if "tp_mode" not in self.parameters:
                settings["tp_mode"] = "risk_multiple"
        frame, assumptions = playbook_inputs(candles, self.timeframe, symbol, settings, None)
        frame["trail"] = supertrend(
            frame, int(settings.get("supertrend_atr_length", 10)), float(settings.get("supertrend_factor", 1.6)),
        )
        flat = int(settings.get("supertrend_flat_bars", 5))
        frame["flat"] = frame["trail"].diff().eq(0).rolling(max(1, flat - 1)).sum().ge(flat - 1)
        width = TIMEFRAME_LENGTHS[self.timeframe].total_seconds() / 60
        quiet = (frame["high"] - frame["low"]).lt(frame["acs"] * float(settings.get("chop_range_acs", 0.8)))
        quiet_bars = (
            ceil(float(settings.get("dax_consolidation_minutes", 13.0)) / width)
            if dax_vwap else int(settings.get("orb_quiet_bars", 2))
        )
        frame["quiet"] = quiet.rolling(quiet_bars).sum().eq(quiet_bars)
        trail = {row.closed_at.to_pydatetime(): row.trail for row in frame.itertuples(index=False) if isfinite(row.trail)}
        self.stops = trail if not dax_vwap else {}
        self.kills = {row.closed_at.to_pydatetime() for row in frame.itertuples(index=False) if row.quiet}
        self.signals = {}
        sessions = []
        if symbol == "XAUUSD":
            sessions.append(("Gold pre-market", "Africa/Johannesburg", 180))
        if symbol == "DAX" or (symbol == "XAUUSD" and settings.get("gold_london", True)) or (
            symbol == "NAS100" and settings.get("us_index_london", False)
        ):
            sessions.append(("London", "Europe/London", 480))
        if symbol != "DAX":
            sessions.append(("New York", "America/New_York", 570))
        box_minutes = TWO_GS_VARIANTS[self.variant]
        entry_window = int(settings.get("entry_window_min", 90))
        for label, timezone, open_minute in sessions:
            local = frame["time"].dt.tz_convert(timezone)
            minute = local.dt.hour * 60 + local.dt.minute - open_minute
            available = frame.loc[minute.ge(-box_minutes) & minute.lt(entry_window) & local.dt.day_of_week.lt(5)]
            for _, day in available.groupby(local.dt.date):
                box = day.loc[minute.lt(0)]
                if len(box) != box_minutes / width or box["quiet"].all():
                    continue
                low, high = float(box["low"].min()), float(box["high"].max())
                if low >= high:
                    continue
                prior_close = float(box["close"].iat[-1])
                for row in day.loc[minute.ge(0)].itertuples(index=False):
                    reversal = dax_vwap and low <= row.vwap <= high
                    if reversal:
                        side = 1 if prior_close < low < row.close < high else (
                            -1 if prior_close > high > row.close > low else 0
                        )
                    else:
                        side = 1 if prior_close <= high < row.close else -1 if prior_close >= low > row.close else 0
                    prior_close = row.close
                    if not side or row.news_blocked or row.quiet or (row.flat and not dax_vwap):
                        continue
                    boundary = (low if side == 1 else high) if reversal else (high if side == 1 else low)
                    stop = low if side == 1 else high
                    stop_type = str(settings.get("orb_stop", "supertrend"))
                    if not dax_vwap and stop_type == "supertrend":
                        stop = row.trail
                    if dax_vwap and not reversal and not side * (row.vwap - boundary) > 0:
                        continue
                    exits = dict(settings)
                    if dax_vwap and "sl_mode" not in self.parameters:
                        exits["sl_mode"] = "fixed"
                    candidate = asia_signal(
                        self.name, self.variant, row, side, instrument, exits,
                        structural_stop=stop, target_levels=(row.pdh, row.r1) if side == 1 else (row.pdl, row.s1),
                        invalidation=boundary, fixed_stop=float(settings.get("orb_fixed_stop", 85.0 if dax_vwap else 80.0)),
                        target_r=1.0 if dax_vwap else 3.0,
                        reasons=("Pre-market box", "VWAP inside range and price reclaimed"
                                 if reversal else "Breakout candle closed outside"),
                    )
                    if candidate is not None:
                        candidate.session = label
                        self.signals[row.closed_at.to_pydatetime()] = candidate
        self.replay = FlipReplay(self.signals, {}, assumptions)

    def on_bar(self, context):
        return self.signals.get(context.current_time)

    def trailing_stop(self, timestamp, direction):
        return self.stops.get(timestamp)

    def close_exit(self, timestamp, direction):
        return "orb_low_volume" if timestamp in self.kills else False

    def allow_entry(self, timestamp, direction, closed_trades):
        day = pd.Timestamp(timestamp).tz_convert("America/New_York").date()
        today = []
        for trade in reversed(closed_trades):
            if pd.Timestamp(trade.entry_time).tz_convert("America/New_York").date() != day:
                break
            today.append(trade)
            if len(today) == 2:
                return False
        return not today or (today[0].pnl < 0 and today[0].direction != direction)
