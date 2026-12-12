"""Analysis of a finished backtest, so every run fills the result tabs on the screen.

It reads the trades the simulator already produced and the candles they happened on. It does
not change the simulator, the strategies or any trade. Everything here is worked out AFTER the
run, and every label used for a trade is worked out from candles up to the signal candle only
(never from later candles).

What it produces (the shapes match the screen's types):
- marketConditions: results grouped by volatility, trend/range, session, weekday, hour, week, month
- maeMfe: how far each trade went against and for you before it closed (in R)
- slTpOptimizer: each trade replayed with other stop/target sizes (in multiples of ATR(14))
- setupGrades: results grouped by how many confluence groups the setup had
- robustness: consistency over time and a Monte Carlo shuffle of the trade results

Important limits (also written into the run's assumptions):
- The labels (volatility regime, trending/ranging, grades) are DEFINED HERE for analysis. They are
  not rules from the strategy videos.
- The stop/target grid replays each trade on its own. Trades that would have overlapped when the
  stop or target changed are still counted, so treat the grid as a guide, not a result.
- Returns here are simple sums of R times the risk percent (not compounded).
"""

import math
from typing import Any, Dict, List, Optional, Sequence

import numpy as np
import pandas as pd

from broker.costs import calculate_round_trip_commission
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from indicators.pivot_points import calculate_pivot_points
from knowledge.operational_definitions import average_candle_sizes_by_active_days

# Stop and target sizes tried by the grid, in multiples of ATR(14) (the simulator's own ATR).
SL_MULTIPLES = [0.5, 1.0, 1.5, 2.0, 3.0]
TP_MULTIPLES = [1.0, 1.5, 2.0, 3.0, 4.0, 5.0]
ACS_STOP_FACTORS = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0]
ACS_TARGET_FACTORS = [0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0]
LOW_SAMPLE = 20            # fewer trades than this gets a warning (the screen says 20)
MIN_TRADES_FOR_LABEL = 30  # fewer trades than this and the stability label is N/A
MIN_TRADES_FOR_OPTIMAL = 10
MIN_CHECK_TRADES_FOR_RECOMMENDATION = 30
MIN_STABLE_NEIGHBOURS = 2
MAX_FORWARD_BARS = 2000    # a replayed trade not finished within this many candles closes there
VOLATILITY_WINDOW = 500    # candles used to rank today's volatility
ACS_BUCKET_MIN_HISTORY = 50  # completed candle sizes needed before calling one low or high
STRUCTURE_WINDOW = 50      # candles used to judge trending vs ranging
MONTE_CARLO_PATHS = 1000
MONTE_CARLO_MAX_STEPS = 200
RUIN_DRAWDOWN_POINTS = 50.0
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
VOLATILITY_ORDER = ["Low", "Normal", "High", "Extreme", "Unknown"]
STRUCTURE_ORDER = ["Trending", "Ranging", "Breakout", "Unknown"]
SESSION_ORDER = ["Asian", "London", "London/NY Overlap", "New York"]
GRADE_ORDER = ["A++", "A+", "A", "B", "Bad"]
SESSION_LABELS = {"Asia": "Asian", "Asian": "Asian"}


def empty_analysis() -> Dict[str, Any]:
    return {
        "tradeDetails": {},
        "marketConditions": {
            "byVolatility": [],
            "byStructure": [],
            "bySession": [],
            "byDayOfWeek": [],
            "byTimeOfDay": [],
            "byWeek": [],
            "byMonth": [],
        },
        "slTpOptimizer": {"slMultiples": [], "tpMultiples": [], "cells": [], "optimalByVolatility": []},
        "acsFactorRecommendation": {
            "stopFactors": ACS_STOP_FACTORS,
            "targetFactors": ACS_TARGET_FACTORS,
            "cells": [],
            "totalTrades": 0,
            "chooseTrades": 0,
            "checkTrades": 0,
            "acsLookbackDays": 0,
            "afterExitCandles": 24,
            "recommendation": None,
            "confidenceNote": "Low confidence: too few trades to trust this result (0 trades).",
            "recommendationSentence": "No factor survived the check period.",
        },
        "afterExitAnalysis": [],
        "maeMfe": [],
        "setupGrades": [],
        "robustness": {
            "walkForwardFolds": [],
            "monteCarloDistribution": [],
            "monteCarloMaxDd95Percent": 0,
            "monteCarloRuinProbabilityPercent": 0,
            "overallStabilityLabel": "N/A",
            "parameterStability": [],
        },
        "assumptions": [],
    }


# ----------------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------------
def _epoch_seconds(times: pd.Series) -> np.ndarray:
    stamps = pd.to_datetime(times, utc=True)
    seconds = (stamps - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta(seconds=1)
    return seconds.to_numpy(dtype="int64")


def _profit_factor(wins_total: float, losses_total: float) -> float:
    if losses_total > 0:
        return min(wins_total / losses_total, 9.99)
    return 9.99 if wins_total > 0 else 0.0


def _bucket(name: str, group: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    pnls = [row["trade"].pnl for row in group]
    rs = [row["trade"].r_multiple for row in group]
    count = len(group)
    wins = sum(1 for value in pnls if value > 0)
    return {
        "bucket": name,
        "trades": count,
        "wins": wins,
        "winRate": round(wins / count * 100, 1),
        "netProfit": round(sum(pnls), 2),
        "expectancyR": round(sum(rs) / count, 2),
        "profitFactor": round(
            _profit_factor(sum(v for v in pnls if v > 0), abs(sum(v for v in pnls if v < 0))), 2
        ),
        "lowSampleWarning": count < LOW_SAMPLE,
    }


def _group_by(rows: Sequence[Dict[str, Any]], key: str, order: Optional[List[str]] = None):
    groups: Dict[str, List[Dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(row[key], []).append(row)
    names = [name for name in (order or []) if name in groups]
    names += sorted(name for name in groups if name not in names)
    return [_bucket(name, groups[name]) for name in names]


# ----------------------------------------------------------------------------
# labels for each trade, from candles up to the signal candle only
# ----------------------------------------------------------------------------
def _volatility_regime(acs: np.ndarray, signal_index: int) -> str:
    """Where the average candle size sits among the last VOLATILITY_WINDOW candles."""
    current = acs[signal_index]
    if not math.isfinite(current):
        return "Unknown"
    window = acs[max(0, signal_index - VOLATILITY_WINDOW + 1) : signal_index + 1]
    window = window[np.isfinite(window)]
    if len(window) < 50:
        return "Unknown"
    rank = (np.sum(window < current) + 0.5 * np.sum(window == current)) / len(window)
    if rank < 0.25:
        return "Low"
    if rank < 0.75:
        return "Normal"
    if rank < 0.95:
        return "High"
    return "Extreme"


def _market_structure(
    close: np.ndarray, candle_range: np.ndarray, acs: np.ndarray, signal_index: int
) -> str:
    """Breakout, trending or ranging, using the last STRUCTURE_WINDOW candles."""
    if signal_index < STRUCTURE_WINDOW or signal_index < 1:
        return "Unknown"
    previous_acs = acs[signal_index - 1]
    if math.isfinite(previous_acs) and previous_acs > 0 and candle_range[signal_index] >= 2 * previous_acs:
        return "Breakout"
    segment = close[signal_index - STRUCTURE_WINDOW : signal_index + 1]
    path = float(np.sum(np.abs(np.diff(segment))))
    if path <= 0:
        return "Unknown"
    efficiency = abs(float(segment[-1] - segment[0])) / path
    return "Trending" if efficiency >= 0.30 else "Ranging"


def _average_candle_size_bucket(acs: np.ndarray, signal_index: int) -> str:
    """Low, Normal or High, against this instrument's own completed candle sizes."""
    value = float(acs[signal_index])
    if not math.isfinite(value):
        return "Unknown"
    history = acs[:signal_index]
    history = history[np.isfinite(history)]
    if len(history) < ACS_BUCKET_MIN_HISTORY:
        return "Unknown"
    low_cut, high_cut = np.quantile(history, [1 / 3, 2 / 3])
    if value <= low_cut:
        return "Low"
    if value <= high_cut:
        return "Normal"
    return "High"


def _previous_day_pivot_levels(candles: pd.DataFrame) -> Dict[int, Dict[str, float]]:
    """Each day's previous completed UTC day pivots, keyed by that day's UTC midnight.

    A day's levels are worked out from the finished candles of the day before it only,
    so no level can ever see a candle from its own day or from later days.
    """
    times = pd.to_datetime(candles["time"], utc=True)
    frame = pd.DataFrame(
        {
            "day": times.dt.floor("D").to_numpy(),
            "high": candles["high"].to_numpy(dtype=float),
            "low": candles["low"].to_numpy(dtype=float),
            "close": candles["close"].to_numpy(dtype=float),
        }
    )
    daily = frame.groupby("day", sort=True).agg(
        high=("high", "max"), low=("low", "min"), close=("close", "last")
    )
    levels_by_day: Dict[int, Dict[str, float]] = {}
    previous = None
    for day, row in daily.iterrows():
        if previous is not None:
            try:
                # The timeframe only names the pivot period; the levels are the traditional
                # daily formula, worked out from the previous completed day.
                report = calculate_pivot_points(
                    "M5",
                    float(previous["high"]),
                    float(previous["low"]),
                    float(previous["close"]),
                )
            except ValueError:
                levels_by_day[int(pd.Timestamp(day).timestamp())] = {}
            else:
                levels_by_day[int(pd.Timestamp(day).timestamp())] = dict(report.levels)
        previous = row
    return levels_by_day


def _pivot_distance_in_candles(
    close_value: float,
    direction: Direction,
    levels: Dict[str, float],
    acs_value: float,
) -> Optional[Dict[str, object]]:
    """The nearest previous-day pivot ahead of the trade, in average candles.

    "Ahead" is the way the trade needs price to go: above the signal close for a buy,
    below it for a sell.
    """
    if not levels or not math.isfinite(acs_value) or acs_value <= 0:
        return None
    ahead = [
        (name, float(level))
        for name, level in levels.items()
        if math.isfinite(float(level))
        and (float(level) > close_value if direction == Direction.BUY else float(level) < close_value)
    ]
    if not ahead:
        return None
    name, level = min(ahead, key=lambda item: abs(item[1] - close_value))
    return {
        "level": name,
        "price": level,
        "candles": round(abs(level - close_value) / acs_value, 2),
    }


def _grade(confluence_count: int) -> str:
    if confluence_count >= 4:
        return "A++"
    if confluence_count == 3:
        return "A+"
    if confluence_count == 2:
        return "A"
    if confluence_count == 1:
        return "B"
    return "Bad"


# ----------------------------------------------------------------------------
# MAE / MFE
# ----------------------------------------------------------------------------
def _exit_index(trade, epoch: np.ndarray, length_seconds: int) -> int:
    stamp = int(trade.exit_time.timestamp())
    if trade.exit_reason in ("stop_loss_gap", "take_profit_gap"):
        return int(np.searchsorted(epoch, stamp))
    return int(np.searchsorted(epoch, stamp - length_seconds))


def _excursions(trade, entry_index, exit_index, high, low) -> Optional[Dict[str, float]]:
    """How far the trade went against (MAE) and for (MFE) you, in multiples of the stop distance."""
    stop_distance = abs(trade.entry_mid_price - trade.sl_price)
    if stop_distance <= 0:
        return None
    gapped = trade.exit_reason in ("stop_loss_gap", "take_profit_gap")
    intrabar_exit = trade.exit_reason.startswith(("stop_loss", "take_profit"))
    last = exit_index - 1 if gapped or intrabar_exit else exit_index
    window_high = [trade.exit_mid_price] if trade.exit_mid_price is not None else []
    window_low = list(window_high)
    if last >= entry_index:
        window_high.append(float(np.max(high[entry_index : last + 1])))
        window_low.append(float(np.min(low[entry_index : last + 1])))
    if not window_high:
        return None
    top, bottom = max(window_high), min(window_low)
    if trade.direction == Direction.BUY:
        adverse, favorable = trade.entry_mid_price - bottom, top - trade.entry_mid_price
    else:
        adverse, favorable = top - trade.entry_mid_price, trade.entry_mid_price - bottom
    return {
        "maeR": round(float(max(adverse, 0.0) / stop_distance), 2),
        "mfeR": round(float(max(favorable, 0.0) / stop_distance), 2),
    }


# ----------------------------------------------------------------------------
# stop / target grid: replay one trade with other stop and target sizes
# ----------------------------------------------------------------------------
def replay_trade_r(
    direction: Direction,
    entry_mid: float,
    atr: float,
    sl_multiple: float,
    tp_multiple: float,
    open_: np.ndarray,
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    config,
    bar_times: Optional[np.ndarray] = None,
    bar_duration: Optional[pd.Timedelta] = None,
) -> float:
    """R result of one trade replayed with another stop/target, using the simulator's own rules.

    `open_`, `high`, `low`, `close` start at the entry candle. The rules copied from the
    simulator: quotes are half a spread away from the middle price, a stop touched in the same
    candle as the target counts first, and a candle that opens beyond the stop or target fills
    at its open.
    """
    half_spread = config.spread_pips * config.pip_size / 2
    stop_distance = atr * sl_multiple
    target_distance = atr * tp_multiple
    buy = direction == Direction.BUY
    if buy:
        stop_price, target_price = entry_mid - stop_distance, entry_mid + target_distance
        open_quote, high_quote, low_quote = open_ - half_spread, high - half_spread, low - half_spread
        stop_gap, target_gap = open_quote <= stop_price, open_quote >= target_price
        stop_hit, target_hit = low_quote <= stop_price, high_quote >= target_price
        quote_to_mid = half_spread
    else:
        stop_price, target_price = entry_mid + stop_distance, entry_mid - target_distance
        open_quote, high_quote, low_quote = open_ + half_spread, high + half_spread, low + half_spread
        stop_gap, target_gap = open_quote >= stop_price, open_quote <= target_price
        stop_hit, target_hit = high_quote >= stop_price, low_quote <= target_price
        quote_to_mid = -half_spread

    any_event = stop_gap | target_gap | stop_hit | target_hit
    if any_event.any():
        first = int(np.argmax(any_event))
        if stop_gap[first] or target_gap[first]:
            exit_mid = float(open_[first])
        elif stop_hit[first]:
            exit_mid = stop_price + quote_to_mid
        else:
            exit_mid = target_price + quote_to_mid
    else:
        exit_mid = float(close[-1])

    sign = 1.0 if buy else -1.0
    pip_value = config.pip_value_per_lot
    commission = calculate_round_trip_commission(1.0, config.commission_per_lot_per_side)
    gross = sign * (exit_mid - entry_mid) / config.pip_size * pip_value
    costs = (config.spread_pips + 2 * config.slippage_pips) * pip_value + commission
    risk = (
        stop_distance / config.pip_size * pip_value
        + (config.spread_pips / 2 + 2 * config.slippage_pips) * pip_value
        + commission
    )
    if config.quote_to_usd_rate_at is not None:
        if bar_times is None or bar_duration is None or len(bar_times) != len(open_):
            raise ValueError(
                "Timestamped bars are required to replay trades with currency conversion."
            )
        entry_time = pd.Timestamp(bar_times[0])
        entry_time = (
            entry_time.tz_localize("UTC")
            if entry_time.tzinfo is None
            else entry_time.tz_convert("UTC")
        )
        entry_rate = config.quote_to_usd_rate_at(entry_time.to_pydatetime())
        if entry_rate is None:
            return float("nan")
        if any_event.any():
            first = int(np.argmax(any_event))
            event_time = pd.Timestamp(bar_times[first])
            event_time = (
                event_time.tz_localize("UTC")
                if event_time.tzinfo is None
                else event_time.tz_convert("UTC")
            )
            exit_time = (
                event_time
                if stop_gap[first] or target_gap[first]
                else event_time + bar_duration
            )
        else:
            exit_time = pd.Timestamp(bar_times[-1])
            exit_time = (
                exit_time.tz_localize("UTC")
                if exit_time.tzinfo is None
                else exit_time.tz_convert("UTC")
            ) + bar_duration
        exit_rate = config.quote_to_usd_rate_at(exit_time.to_pydatetime())
        if exit_rate is None:
            return float("nan")
        quote_costs = (config.spread_pips + 2 * config.slippage_pips) * pip_value
        quote_risk = (
            stop_distance / config.pip_size * pip_value
            + (config.spread_pips / 2 + 2 * config.slippage_pips) * pip_value
        )
        return (gross * exit_rate - quote_costs * exit_rate - commission) / (
            quote_risk * entry_rate + commission
        )
    return (gross - costs) / risk if risk > 0 else 0.0


def _split_choose_and_check(rows: Sequence[Dict[str, Any]]):
    """Split trades in entry-time order, keeping the final 30% out of choosing."""
    ordered = sorted(rows, key=lambda row: row["entry_ts"])
    choose_count = int(len(ordered) * 0.70)
    return ordered[:choose_count], ordered[choose_count:]


def _factor_summary(values: np.ndarray, risk_percent: float) -> Optional[Dict[str, Any]]:
    values = values[np.isfinite(values)]
    if len(values) == 0:
        return None
    gains = float(values[values > 0].sum())
    losses = float(-values[values < 0].sum())
    return {
        "expectancyR": round(float(values.mean()), 2),
        "netReturnPercent": round(float(values.sum()) * risk_percent, 2),
        "winRate": round(float(np.mean(values > 0)) * 100, 1),
        "profitFactor": round(_profit_factor(gains, losses), 2),
        "trades": int(len(values)),
    }


def _recommend_acs_factor(cells, total_trades, choose_trades, check_trades):
    """Prefer a positive 3-by-3 neighbourhood, then higher choose-period expectancy."""
    confidence = (
        f"Low confidence: too few trades to trust this result ({total_trades} trades)."
        if total_trades < 100
        else (
            f"Moderate confidence: {total_trades} trades; results remain unverified."
            if total_trades < 300
            else f"More data is available ({total_trades} trades), but results remain unverified."
        )
    )
    eligible = []
    for cell in cells:
        choose = cell["choose"]
        check = cell["check"]
        if (
            choose is not None
            and check is not None
            and choose["trades"] >= MIN_TRADES_FOR_OPTIMAL
            and check["trades"] >= MIN_CHECK_TRADES_FOR_RECOMMENDATION
            and choose["expectancyR"] > 0
            and check["expectancyR"] > 0
        ):
            eligible.append(cell)

    for cell in cells:
        neighbours = [
            other
            for other in eligible
            if other is not cell
            and abs(other["stopFactor"] - cell["stopFactor"]) <= 0.5
            and abs(other["targetFactor"] - cell["targetFactor"]) <= 0.5
        ]
        cell["stableNeighbourCount"] = len(neighbours)

    stable = [
        cell
        for cell in eligible
        if cell["stableNeighbourCount"] >= MIN_STABLE_NEIGHBOURS
    ]
    recommendation = None
    sentence = "No factor survived the check period."
    if stable and choose_trades >= MIN_TRADES_FOR_OPTIMAL and check_trades >= MIN_CHECK_TRADES_FOR_RECOMMENDATION:
        best = max(
            stable,
            key=lambda cell: (
                cell["stableNeighbourCount"],
                cell["choose"]["expectancyR"],
                cell["check"]["expectancyR"],
            ),
        )
        recommendation = {
            "stopFactor": best["stopFactor"],
            "targetFactor": best["targetFactor"],
            "choose": best["choose"],
            "check": best["check"],
            "stableNeighbourCount": best["stableNeighbourCount"],
        }
        sentence = (
            f"The suggested stop is {best['stopFactor']:.2f} ACS and the target is "
            f"{best['targetFactor']:.2f} ACS; this nearby group was positive in both "
            "the first 70% and the later 30% of trades."
        )

    return {
        "stopFactors": ACS_STOP_FACTORS,
        "targetFactors": ACS_TARGET_FACTORS,
        "cells": cells,
        "totalTrades": total_trades,
        "chooseTrades": choose_trades,
        "checkTrades": check_trades,
        "acsLookbackDays": 0,
        "afterExitCandles": 24,
        "recommendation": recommendation,
        "confidenceNote": confidence,
        "recommendationSentence": sentence,
        "minimumCheckTrades": MIN_CHECK_TRADES_FOR_RECOMMENDATION,
    }


def _after_exit_metrics(
    trade,
    epoch,
    high,
    low,
    acs,
    requested_candles,
    half_spread,
    length_seconds,
):
    """Describe price action strictly after an exit; this never participates in execution."""
    stop_exit = trade.exit_reason.startswith("stop_loss")

    exit_time = int(trade.exit_time.timestamp())
    if trade.exit_reason in ("stop_loss_gap", "take_profit_gap"):
        exit_time += length_seconds
    first = int(np.searchsorted(epoch, exit_time, side="left"))
    last = min(len(epoch), first + requested_candles)
    observed = last - first
    reached_target = None
    favorable_acs = None
    acs_value = float(acs) if acs is not None else float("nan")

    if observed > 0:
        if stop_exit and trade.tp_price is not None:
            reached_target = False
            if trade.direction == Direction.BUY:
                reached_target = bool(
                    np.any(high[first:last] - half_spread >= trade.tp_price)
                )
            else:
                reached_target = bool(
                    np.any(low[first:last] + half_spread <= trade.tp_price)
                )
        if math.isfinite(acs_value) and acs_value > 0 and trade.exit_mid_price is not None:
            if trade.direction == Direction.BUY:
                favorable_distance = float(np.max(high[first:last])) - trade.exit_mid_price
            else:
                favorable_distance = trade.exit_mid_price - float(np.min(low[first:last]))
            favorable_acs = round(max(favorable_distance, 0.0) / acs_value, 2)

    return {
        "tradeId": trade.id,
        "exitReason": trade.exit_reason,
        "candlesRequested": requested_candles,
        "candlesObserved": observed,
        "originalTargetReachedAfterStop": reached_target,
        "favorableMoveAcs": favorable_acs,
        "averageCandleSize": (
            round(acs_value, 8) if math.isfinite(acs_value) and acs_value > 0 else None
        ),
    }


def analyse_exit_review(trades, candles, half_spread, candle_seconds, window_minutes):
    """Review saved bracket exits against completed M1 quotes, in recorded time order."""
    times = (
        _epoch_seconds(candles["time"])
        if not candles.empty else np.array([], dtype=np.int64)
    )
    opens = candles["open"].to_numpy(dtype=float)
    highs = candles["high"].to_numpy(dtype=float)
    lows = candles["low"].to_numpy(dtype=float)
    points = []
    for trade in trades:
        reason = trade.get("exitReason") or trade.get("notes") or ""
        stopped = reason.startswith("stop_loss")
        is_target_exit = reason.startswith("take_profit") or reason == "runner"
        if not (stopped or is_target_exit):
            continue
        opened = pd.to_datetime(trade.get("openedAt"), utc=True, errors="coerce")
        closed = pd.to_datetime(trade.get("closedAt"), utc=True, errors="coerce")
        if pd.isna(opened) or pd.isna(closed) or closed < opened:
            continue
        direction = str(trade.get("direction", "")).lower()
        entry, stop, target = (trade.get(key) for key in ("entryPrice", "stopLoss", "takeProfit"))
        if direction not in ("buy", "sell") or entry is None or stop is None:
            continue
        side = 1 if direction == "buy" else -1
        entry, stop = side * entry, side * stop
        target = side * target if target is not None and side * target > entry else None
        distance = entry - stop

        def move(value):
            return {
                "price": round(value, 8),
                "r": round(value / distance, 4) if distance > 0 else None,
            } if value is not None else None

        start, exit_stamp = int(opened.timestamp()), int(closed.timestamp())
        # The replay stamps an intrabar fill at the replay candle's close. Refine
        # its pre-exit range with M1 up to the first trigger, excluding that
        # minute's wick because it may have happened after the fill.
        exit_bar_start = max(start, exit_stamp - candle_seconds)
        pre_end = exit_stamp if reason.endswith("_gap") else exit_bar_start
        first, last = map(int, np.searchsorted(times, [start, pre_end]))
        pre_complete = last - first == (pre_end - start) // 60
        before_move = None
        extension = extension_minute = barrier_minute = None
        observed = 0
        status = "unavailable"
        if half_spread is not None:
            stop_wick, target_wick = (lows, highs) if side == 1 else (highs, lows)
            trigger = stop if stopped else target
            trigger_open = None
            if not reason.endswith("_gap") and trigger is not None:
                pre_trigger_found = False
                for stamp in range(pre_end, exit_stamp, 60):
                    if last >= len(times) or times[last] != stamp:
                        break
                    wick = stop_wick[last] if stopped else target_wick[last]
                    quote = side * float(wick) - half_spread
                    if (quote <= trigger if stopped else quote >= trigger):
                        opening = side * float(opens[last]) - half_spread
                        if (opening > trigger if stopped else opening < trigger):
                            trigger_open = opening
                        pre_trigger_found = True
                        break
                    last += 1
                pre_complete = pre_complete and pre_trigger_found
            candidates = [trigger_open] if trigger_open is not None else []
            if last > first:
                if stopped:
                    candidates.append(float(np.max(side * target_wick[first:last])) - half_spread)
                else:
                    candidates.append(float(np.min(side * stop_wick[first:last])) - half_spread)
            if candidates and stopped and target is not None:
                before_move = max(0.0, target - max(candidates))
            elif candidates and is_target_exit:
                before_move = max(0.0, entry - min(candidates))
            if stopped or target is not None:
                anchor = stop if stopped else target
                barrier = target if stopped else entry
                # Orient quotes so positive movement always means going farther
                # beyond the exit level. The terminating barrier is on the other side.
                travel_side = -1 if stopped else 1
                anchor *= travel_side
                barrier = barrier * travel_side if barrier is not None else None
                status = "window"
                first = int(np.searchsorted(times, exit_stamp))
                for minute in range(window_minutes):
                    index = first + minute
                    if index >= len(times) or times[index] != exit_stamp + minute * 60:
                        status = "gap"
                        break
                    observed += 1
                    sign = side * travel_side
                    spread = half_spread * travel_side
                    opening = sign * float(opens[index]) - spread
                    is_buy_travel = sign == 1
                    farther = float(highs[index]) if is_buy_travel else -float(lows[index])
                    nearer = float(lows[index]) if is_buy_travel else -float(highs[index])
                    opening_move = max(0.0, opening - anchor)
                    if extension is None or opening_move > extension:
                        extension, extension_minute = opening_move, minute
                    if barrier is not None and opening <= barrier:
                        status, barrier_minute = "barrier", minute
                        break
                    candle_move = max(0.0, farther - spread - anchor)
                    if barrier is not None and nearer - spread <= barrier:
                        status = "ambiguous" if candle_move > extension + 1e-10 else "barrier"
                        barrier_minute = minute + 1
                        break
                    if candle_move > extension:
                        extension, extension_minute = candle_move, minute + 1

        points.append({
            "tradeId": trade["id"],
            "pair": trade.get("pair"),
            "exitReason": reason,
            "kind": "stop" if stopped else "target",
            "hasTarget": target is not None,
            "minutesObserved": observed,
            "status": status,
            "moveBeyondExit": move(extension),
            "moveMinute": extension_minute if extension else None,
            "barrierMinute": barrier_minute,
            "beforeExitMove": move(before_move),
            "beforeExitComplete": pre_complete and reason != "stop_loss_both_touched",
            "exitBarBothTouched": reason == "stop_loss_both_touched",
        })
    return points


def summarize_exit_review(points):
    def distribution(rows, key):
        values = [point[key]["r"] for point in rows if point[key] is not None and point[key]["r"] is not None]
        percentiles = np.percentile(values, [50, 75, 90]).tolist() if values else [None] * 3
        return dict(zip(("count", "medianR", "p75R", "p90R"), [len(values), *percentiles]))

    stopped = [point for point in points if point["kind"] == "stop"]
    targets = [point for point in points if point["kind"] == "target"]
    known_stops = [
        point for point in stopped if point["hasTarget"] and (
            point["barrierMinute"] is not None or point["status"] == "window"
        )
    ]
    recovered = [point for point in known_stops if point["barrierMinute"] is not None]
    return {
        "targetExits": len(targets),
        "originalStopExits": len(stopped),
        "stopsCheckedForRecovery": len(known_stops),
        "stopsRecovered": len(recovered),
        "gaps": sum(point["status"] == "gap" for point in points),
        "ambiguous": sum(point["status"] == "ambiguous" or point["exitBarBothTouched"] for point in points),
        "unavailable": sum(point["status"] == "unavailable" for point in points),
        "targetExtension": distribution(
            [point for point in targets if point["status"] in ("barrier", "window")], "moveBeyondExit"
        ),
        "recoveredStopOvershoot": distribution(
            [point for point in recovered if point["status"] == "barrier"], "moveBeyondExit"
        ),
        "targetShortfall": distribution(
            [point for point in stopped if point["beforeExitComplete"]], "beforeExitMove"
        ),
        "targetTradeAdverseMove": distribution(
            [point for point in targets if point["beforeExitComplete"]], "beforeExitMove"
        ),
    }


# ----------------------------------------------------------------------------
# robustness
# ----------------------------------------------------------------------------
def _walk_forward(rows, start_stamp, end_stamp, starting_balance) -> List[Dict[str, Any]]:
    """Five equal time blocks; fold k = blocks 1..k against block k+1. Settings are NOT refitted."""
    if not rows or end_stamp <= start_stamp:
        return []
    edges = [start_stamp + (end_stamp - start_stamp) * i / 5 for i in range(6)]

    def stats(selected):
        if not selected:
            return 0.0, 0.0
        pnl = sum(row["trade"].pnl for row in selected)
        expectancy = sum(row["trade"].r_multiple for row in selected) / len(selected)
        return pnl / starting_balance * 100, expectancy

    def label(a, b):
        first = pd.Timestamp(a, unit="s", tz="UTC").strftime("%Y-%m-%d")
        last = pd.Timestamp(b, unit="s", tz="UTC").strftime("%Y-%m-%d")
        return f"{first} to {last}"

    folds = []
    for k in range(1, 5):
        in_sample = [r for r in rows if r["entry_ts"] < edges[k]]
        out_sample = [
            r for r in rows
            if edges[k] <= r["entry_ts"] and (r["entry_ts"] < edges[k + 1] or k == 4)
        ]
        in_return, in_expectancy = stats(in_sample)
        out_return, out_expectancy = stats(out_sample)
        efficiency = out_expectancy / in_expectancy if in_expectancy > 0 and out_sample else 0.0
        folds.append(
            {
                "fold": f"Fold {k}",
                "inSamplePeriod": label(edges[0], edges[k]),
                "outOfSamplePeriod": label(edges[k], edges[k + 1]),
                "inSampleReturnPercent": round(in_return, 2),
                "outOfSampleReturnPercent": round(out_return, 2),
                "inSampleExpectancyR": round(in_expectancy, 2),
                "outOfSampleExpectancyR": round(out_expectancy, 2),
                "efficiencyRatio": round(efficiency, 2),
                "_out_trades": len(out_sample),
            }
        )
    return folds


def _monte_carlo(r_values: np.ndarray, risk_percent: float):
    """Shuffle (with replacement) the trade results many times to see the range of outcomes."""
    count = len(r_values)
    generator = np.random.default_rng(12345)
    picks = generator.integers(0, count, size=(MONTE_CARLO_PATHS, count))
    steps = np.concatenate(
        [np.zeros((MONTE_CARLO_PATHS, 1)), np.cumsum(r_values[picks], axis=1) * risk_percent], axis=1
    )
    peaks = np.maximum.accumulate(steps, axis=1)
    drawdowns = peaks - steps
    shown = np.unique(np.linspace(0, count, min(count, MONTE_CARLO_MAX_STEPS) + 1).astype(int))
    p5, p25, p50, p75, p95 = np.percentile(steps[:, shown], [5, 25, 50, 75, 95], axis=0)
    dd50, dd95 = np.percentile(drawdowns[:, shown], [50, 95], axis=0)
    distribution = [
        {
            "tradeIndex": int(index),
            "p5": round(float(p5[i]), 2),
            "p25": round(float(p25[i]), 2),
            "p50": round(float(p50[i]), 2),
            "p75": round(float(p75[i]), 2),
            "p95": round(float(p95[i]), 2),
            "drawdownP50": round(float(dd50[i]), 2),
            "drawdownP95": round(float(dd95[i]), 2),
        }
        for i, index in enumerate(shown)
    ]
    worst = drawdowns.max(axis=1)
    return (
        distribution,
        round(float(np.percentile(worst, 95)), 2),
        round(float(np.mean(worst >= RUIN_DRAWDOWN_POINTS) * 100), 1),
        float(np.percentile(steps[:, -1], 5)),
    )


def _stability_label(rows, folds, monte_carlo_p5_final) -> str:
    if len(rows) < MIN_TRADES_FOR_LABEL:
        return "N/A"
    expectancy = sum(row["trade"].r_multiple for row in rows) / len(rows)
    scored = [fold for fold in folds if fold["_out_trades"] > 0]
    positive_share = (
        sum(1 for fold in scored if fold["outOfSampleExpectancyR"] > 0) / len(scored) if scored else 0.0
    )
    if expectancy > 0 and positive_share >= 0.75 and monte_carlo_p5_final > 0:
        return "Robust"
    if expectancy > 0 and positive_share >= 0.5:
        return "Moderate"
    return "Fragile"


# ----------------------------------------------------------------------------
# the one entry point
# ----------------------------------------------------------------------------
def analyse_backtest(
    trades: Sequence[Any],
    signals: Dict[Any, Any],
    candles: pd.DataFrame,
    atr_values: Sequence[float],
    timeframe: str,
    config,
    starting_balance: float,
    risk_percent: float,
    acs_lookback_days: int = 0,
    after_exit_candles: int = 24,
    include_pooled_inputs: bool = False,
) -> Dict[str, Any]:
    """Work out every analysis tab for one finished backtest."""
    result = empty_analysis()
    if isinstance(acs_lookback_days, bool) or not isinstance(acs_lookback_days, int) or acs_lookback_days < 0:
        raise ValueError("acs_lookback_days must be a non-negative integer.")
    if isinstance(after_exit_candles, bool) or not isinstance(after_exit_candles, int) or after_exit_candles <= 0:
        raise ValueError("after_exit_candles must be a positive integer.")
    result["acsFactorRecommendation"]["acsLookbackDays"] = acs_lookback_days
    result["acsFactorRecommendation"]["afterExitCandles"] = after_exit_candles
    if not trades or candles is None or len(candles) == 0:
        return result

    length_seconds = int(TIMEFRAME_LENGTHS[timeframe.upper()].total_seconds())
    epoch = _epoch_seconds(candles["time"])
    open_ = candles["open"].to_numpy(dtype=float)
    high = candles["high"].to_numpy(dtype=float)
    low = candles["low"].to_numpy(dtype=float)
    close = candles["close"].to_numpy(dtype=float)
    bar_times = (
        pd.to_datetime(candles["time"], utc=True).to_numpy()
        if config.quote_to_usd_rate_at is not None
        else None
    )
    bar_duration = (
        pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
        if bar_times is not None
        else None
    )
    candle_range = high - low
    acs = (
        pd.Series(candle_range).rolling(20, min_periods=1).mean().to_numpy()
        if acs_lookback_days == 0
        else average_candle_sizes_by_active_days(candles, acs_lookback_days)
    )
    atr = np.asarray(atr_values, dtype=float)
    pivot_levels_by_day = _previous_day_pivot_levels(candles)

    rows: List[Dict[str, Any]] = []
    for trade in trades:
        entry_ts = int(trade.entry_time.timestamp())
        entry_index = int(np.searchsorted(epoch, entry_ts))
        if entry_index >= len(epoch) or epoch[entry_index] != entry_ts or entry_index < 1:
            continue
        signal_index = entry_index - 1
        signal = signals.get(trade.signal_time) if signals else None
        entered = pd.Timestamp(entry_ts, unit="s", tz="UTC")
        # The signal candle is the last completed candle before the entry, so its close is
        # one candle length after the candle's own start time.
        signal_close_time = pd.Timestamp(
            int(epoch[signal_index]) + length_seconds, unit="s", tz="UTC"
        )
        signal_levels = pivot_levels_by_day.get(
            int(signal_close_time.floor("D").timestamp()), {}
        )
        signal_close_price = float(close[signal_index])
        pivot_distance = _pivot_distance_in_candles(
            signal_close_price,
            trade.direction,
            signal_levels,
            float(acs[signal_index]),
        )
        session = SESSION_LABELS.get(getattr(signal, "session", "Unknown"), getattr(signal, "session", "Unknown"))
        rows.append(
            {
                "trade": trade,
                "entry_ts": entry_ts,
                "entry_index": entry_index,
                "signal_index": signal_index,
                "volatility": _volatility_regime(acs, signal_index),
                "structure": _market_structure(close, candle_range, acs, signal_index),
                "acsBucket": _average_candle_size_bucket(acs, signal_index),
                "pivotLevel": pivot_distance["level"] if pivot_distance else None,
                "pivotDistanceAcs": pivot_distance["candles"] if pivot_distance else None,
                "hourUtc": f"{signal_close_time.hour:02d}:00",
                "session": session,
                "weekday": WEEKDAYS[entered.weekday()],
                "hour": f"{entered.hour:02d}:00",
                "week": f"Week {(entered.day - 1) // 7 + 1}",
                "month": entered.strftime("%Y-%m"),
                "grade": _grade(int(getattr(signal, "confluence_count", 0))) if signal is not None else "Bad",
                "has_signal": signal is not None,
                "acs": getattr(signal, "average_candle_size", None)
                if signal is not None
                else None,
            }
        )
    rows.sort(key=lambda row: row["entry_ts"])
    if not rows:
        return result

    # --- MAE / MFE and per-trade details ---
    mae_mfe_points = []
    after_exit_points = []
    for row in rows:
        trade = row["trade"]
        exit_index = _exit_index(trade, epoch, length_seconds)
        excursion = _excursions(trade, row["entry_index"], exit_index, high, low)
        row["mae_r"] = excursion["maeR"] if excursion else 0.0
        row["mfe_r"] = excursion["mfeR"] if excursion else 0.0
        if row["acs"] is None or not math.isfinite(float(row["acs"])) or float(row["acs"]) <= 0:
            row["acs"] = acs[row["signal_index"]]
        after_exit = _after_exit_metrics(
            trade,
            epoch,
            high,
            low,
            row["acs"],
            after_exit_candles,
            config.spread_pips * config.pip_size / 2,
            length_seconds,
        )
        if after_exit is not None:
            after_exit_points.append(after_exit)
        atr_here = atr[row["signal_index"]] if row["signal_index"] < len(atr) else float("nan")
        result["tradeDetails"][trade.id] = {
            "maeR": row["mae_r"],
            "mfeR": row["mfe_r"],
            "hindsightAnalysis": after_exit,
            "setupGrade": row["grade"] if row["has_signal"] else "N/A",
            "marketConditions": {
                "volatilityRegime": row["volatility"],
                "marketStructure": row["structure"],
                "averageCandleSizeBucket": row["acsBucket"],
                "previousDayPivotLevel": row["pivotLevel"],
                "previousDayPivotDistanceAcs": row["pivotDistanceAcs"],
                "hourUtc": row["hourUtc"],
                "session": row["session"],
                "spreadPips": config.spread_pips,
                "atrPips": round(float(atr_here) / config.pip_size, 1) if math.isfinite(atr_here) else 0.0,
            },
        }
        if excursion is not None:
            mae_mfe_points.append(
                {
                    "tradeId": trade.id,
                    "pair": trade.symbol,
                    "outcome": "win" if trade.pnl > 0 else "loss",
                    "maeR": row["mae_r"],
                    "mfeR": row["mfe_r"],
                    "rMultiple": round(trade.r_multiple, 2),
                    "setupGrade": row["grade"] if row["has_signal"] else "Bad",
                }
            )
    result["maeMfe"] = mae_mfe_points
    result["afterExitAnalysis"] = after_exit_points

    # --- market conditions ---
    result["marketConditions"] = {
        "byVolatility": _group_by(rows, "volatility", VOLATILITY_ORDER),
        "byStructure": _group_by(rows, "structure", STRUCTURE_ORDER),
        "bySession": _group_by(rows, "session", SESSION_ORDER),
        "byDayOfWeek": _group_by(rows, "weekday", WEEKDAYS),
        "byTimeOfDay": _group_by(rows, "hour", [f"{h:02d}:00" for h in range(24)]),
        "byWeek": _group_by(rows, "week", [f"Week {n}" for n in range(1, 6)]),
        "byMonth": _group_by(rows, "month"),
    }

    # --- setup grades ---
    grades = []
    for name in GRADE_ORDER:
        group = [row for row in rows if row["has_signal"] and row["grade"] == name]
        if not group:
            continue
        summary = _bucket(name, group)
        grades.append(
            {
                "grade": name,
                "trades": summary["trades"],
                "wins": summary["wins"],
                "winRate": summary["winRate"],
                "expectancyR": summary["expectancyR"],
                "profitFactor": summary["profitFactor"],
                "netProfit": summary["netProfit"],
            }
        )
    result["setupGrades"] = grades

    # --- stop / target grid ---
    cells_r = np.full((len(rows), len(SL_MULTIPLES) * len(TP_MULTIPLES)), np.nan)
    for number, row in enumerate(rows):
        atr_here = atr[row["signal_index"]]
        if not math.isfinite(atr_here) or atr_here <= 0:
            continue
        start = row["entry_index"]
        stop = min(len(epoch), start + MAX_FORWARD_BARS)
        trade = row["trade"]
        cell = 0
        for sl_multiple in SL_MULTIPLES:
            for tp_multiple in TP_MULTIPLES:
                cells_r[number, cell] = replay_trade_r(
                    trade.direction,
                    trade.entry_mid_price,
                    float(atr_here),
                    sl_multiple,
                    tp_multiple,
                    open_[start:stop],
                    high[start:stop],
                    low[start:stop],
                    close[start:stop],
                    config,
                    bar_times[start:stop] if bar_times is not None else None,
                    bar_duration,
                )
                cell += 1

    def cell_summary(values: np.ndarray, sl_multiple: float, tp_multiple: float) -> Optional[Dict[str, Any]]:
        values = values[np.isfinite(values)]
        if len(values) == 0:
            return None
        gains, losses = float(values[values > 0].sum()), float(-values[values < 0].sum())
        return {
            "slAtrMultiple": sl_multiple,
            "tpAtrMultiple": tp_multiple,
            "expectancyR": round(float(values.mean()), 2),
            "netReturnPercent": round(float(values.sum()) * risk_percent, 2),
            "winRate": round(float(np.mean(values > 0)) * 100, 1),
            "profitFactor": round(_profit_factor(gains, losses), 2),
            "trades": int(len(values)),
        }

    cells = []
    index = 0
    for sl_multiple in SL_MULTIPLES:
        for tp_multiple in TP_MULTIPLES:
            summary = cell_summary(cells_r[:, index], sl_multiple, tp_multiple)
            if summary is not None:
                cells.append(summary)
            index += 1

    optimal = []
    for regime in ["Low", "Normal", "High", "Extreme"]:
        mask = np.array([row["volatility"] == regime for row in rows])
        if mask.sum() < MIN_TRADES_FOR_OPTIMAL:
            continue
        best = None
        index = 0
        for sl_multiple in SL_MULTIPLES:
            for tp_multiple in TP_MULTIPLES:
                summary = cell_summary(cells_r[mask, index], sl_multiple, tp_multiple)
                if summary is not None and (best is None or summary["expectancyR"] > best["expectancyR"]):
                    best = summary
                index += 1
        if best is not None:
            optimal.append(
                {
                    "volatilityRegime": regime,
                    "bestSlAtr": best["slAtrMultiple"],
                    "bestTpAtr": best["tpAtrMultiple"],
                    "expectancyR": best["expectancyR"],
                    "winRate": best["winRate"],
                    "netReturnPercent": best["netReturnPercent"],
                    "trades": best["trades"],
                }
            )
    result["slTpOptimizer"] = {
        "slMultiples": SL_MULTIPLES,
        "tpMultiples": TP_MULTIPLES,
        "cells": cells,
        "optimalByVolatility": optimal,
    }

    # --- ACS factor recommendation: choose on 70%, then check on the later 30% ---
    choose_rows, check_rows = _split_choose_and_check(rows)
    factor_count = len(ACS_STOP_FACTORS) * len(ACS_TARGET_FACTORS)
    factor_results = np.full((len(rows), factor_count), np.nan)
    for number, row in enumerate(rows):
        acs_here = row["acs"]
        if acs_here is None or not math.isfinite(float(acs_here)) or float(acs_here) <= 0:
            continue
        trade = row["trade"]
        start = row["entry_index"]
        stop = min(len(epoch), start + MAX_FORWARD_BARS)
        cell = 0
        for stop_factor in ACS_STOP_FACTORS:
            for target_factor in ACS_TARGET_FACTORS:
                factor_results[number, cell] = replay_trade_r(
                    trade.direction,
                    trade.entry_mid_price,
                    float(acs_here),
                    stop_factor,
                    target_factor,
                    open_[start:stop],
                    high[start:stop],
                    low[start:stop],
                    close[start:stop],
                    config,
                    bar_times[start:stop] if bar_times is not None else None,
                    bar_duration,
                )
                cell += 1

    factor_cells = []
    choose_end = len(choose_rows)
    index = 0
    for stop_factor in ACS_STOP_FACTORS:
        for target_factor in ACS_TARGET_FACTORS:
            factor_cells.append(
                {
                    "stopFactor": stop_factor,
                    "targetFactor": target_factor,
                    "choose": _factor_summary(
                        factor_results[:choose_end, index], risk_percent
                    ),
                    "check": _factor_summary(
                        factor_results[choose_end:, index], risk_percent
                    ),
                }
            )
            index += 1
    result["acsFactorRecommendation"] = _recommend_acs_factor(
        factor_cells,
        len(rows),
        len(choose_rows),
        len(check_rows),
    )
    result["acsFactorRecommendation"]["acsLookbackDays"] = acs_lookback_days
    result["acsFactorRecommendation"]["afterExitCandles"] = after_exit_candles

    if include_pooled_inputs:
        pooled_inputs = []
        for number, row in enumerate(rows):
            trade = row["trade"]

            def finite_list(values):
                return [
                    float(value) if math.isfinite(float(value)) else None
                    for value in values
                ]

            pooled_inputs.append(
                {
                    "tradeId": trade.id,
                    "pair": trade.symbol,
                    "entryTime": pd.Timestamp(row["entry_ts"], unit="s", tz="UTC").isoformat(),
                    "rMultiple": float(trade.r_multiple),
                    "volatility": row["volatility"],
                    "structure": row["structure"],
                    "session": row["session"],
                    "weekday": row["weekday"],
                    "hour": row["hour"],
                    "week": row["week"],
                    "month": row["month"],
                    "grade": row["grade"] if row["has_signal"] else "N/A",
                    "hasSignal": bool(row["has_signal"]),
                    "maeR": float(row["mae_r"]),
                    "mfeR": float(row["mfe_r"]),
                    "acs": (
                        float(row["acs"])
                        if row["acs"] is not None and math.isfinite(float(row["acs"]))
                        else None
                    ),
                    "hindsight": result["tradeDetails"][trade.id]["hindsightAnalysis"],
                    "slTpR": finite_list(cells_r[number]),
                    "acsFactorR": finite_list(factor_results[number]),
                }
            )
        result["pooledTradeInputs"] = pooled_inputs

    # --- robustness ---
    folds = _walk_forward(rows, int(epoch[0]), int(epoch[-1]) + length_seconds, starting_balance)
    r_values = np.array([row["trade"].r_multiple for row in rows], dtype=float)
    distribution: List[Dict[str, Any]] = []
    max_drawdown_95 = 0.0
    ruin = 0.0
    p5_final = 0.0
    if len(rows) >= MIN_TRADES_FOR_OPTIMAL:
        distribution, max_drawdown_95, ruin, p5_final = _monte_carlo(r_values, risk_percent)
    label = _stability_label(rows, folds, p5_final)
    for fold in folds:
        fold.pop("_out_trades", None)
    result["robustness"] = {
        "walkForwardFolds": folds,
        "monteCarloDistribution": distribution,
        "monteCarloMaxDd95Percent": max_drawdown_95,
        "monteCarloRuinProbabilityPercent": ruin,
        "overallStabilityLabel": label,
        "parameterStability": [],
    }

    result["assumptions"] = [
        "Analysis labels (volatility regime, trending/ranging, setup grades) are defined by this tool for "
        "analysis. They are not rules from the strategy videos.",
        f"Volatility regime: today's 20-candle average range ranked against the last {VOLATILITY_WINDOW} "
        "candles (Low under 25%, Normal 25-75%, High 75-95%, Extreme above 95%).",
        f"Trending or ranging: the last {STRUCTURE_WINDOW} candles' net move divided by total movement "
        "(30% or more is Trending); a signal candle at least twice the recent average range is Breakout.",
        "Setup grade comes from the number of confluence groups: 4 = A++, 3 = A+, 2 = A, 1 = B, 0 = Bad.",
        "Times of day, weekdays, weeks and months use the trade's entry time in UTC.",
        "MAE and MFE use middle prices and are shown in multiples of the stop distance.",
        (
            f"Hindsight analysis looks at up to the next {after_exit_candles} candles after an exit. "
            "It is display-only and does not change trades, sizing, or signals."
        ),
        (
            "The ACS-factor recommendation tests high-to-low average candle size factors. It chooses "
            "from the first 70% of trades by entry time and checks the last 30%; at least "
            f"{MIN_CHECK_TRADES_FOR_RECOMMENDATION} check trades and a positive neighbouring area are required."
        ),
        "Stop/target grid: each trade is replayed alone with the other stop and target sizes (multiples of "
        "ATR(14)); trades that would have overlapped are still counted, so this is a guide, not a result. "
        f"A replayed trade not finished within {MAX_FORWARD_BARS} candles closes there. Returns are simple "
        "sums of R times the risk percent.",
        "Robustness: five equal time blocks with settings kept fixed (no refitting), so it checks consistency "
        f"over time. Monte Carlo reshuffles the trade results {MONTE_CARLO_PATHS} times; 'ruin' means losing "
        f"{RUIN_DRAWDOWN_POINTS:g} percentage points from a peak. With fewer than {MIN_TRADES_FOR_LABEL} trades the "
        "stability label is N/A.",
    ]
    return result


def analyse_pooled_inputs(
    pooled_inputs: Sequence[Dict[str, Any]],
    risk_percent: float,
    acs_lookback_days: int = 0,
    after_exit_candles: int = 24,
) -> Dict[str, Any]:
    """Combine per-trade, unit-free analysis inputs from separate instruments."""
    ordered = sorted(
        pooled_inputs,
        key=lambda row: (pd.Timestamp(row["entryTime"]), str(row["pair"]), str(row["tradeId"])),
    )
    if not ordered:
        empty = empty_analysis()
        empty["acsFactorRecommendation"]["acsLookbackDays"] = acs_lookback_days
        empty["acsFactorRecommendation"]["afterExitCandles"] = after_exit_candles
        return {
            "marketConditions": empty["marketConditions"],
            "slTpOptimizer": empty["slTpOptimizer"],
            "acsFactorRecommendation": empty["acsFactorRecommendation"],
            "maeMfe": [],
            "afterExitAnalysis": [],
            "setupGrades": [],
            "robustness": empty["robustness"],
        }

    def values_at(rows, key, index=None):
        values = []
        for row in rows:
            value = row.get(key)
            if index is not None:
                value = value[index] if value and index < len(value) else None
            values.append(float(value) if value is not None else float("nan"))
        return np.asarray(values, dtype=float)

    def r_bucket(name, group):
        r_values = values_at(group, "rMultiple")
        r_values = r_values[np.isfinite(r_values)]
        wins = int(np.sum(r_values > 0))
        gains = float(r_values[r_values > 0].sum())
        losses = float(-r_values[r_values < 0].sum())
        count = len(r_values)
        return {
            "bucket": name,
            "trades": count,
            "wins": wins,
            "winRate": round(wins / count * 100, 1) if count else 0.0,
            "netR": round(float(r_values.sum()), 2),
            "expectancyR": round(float(r_values.mean()), 2) if count else 0.0,
            "profitFactor": round(_profit_factor(gains, losses), 2),
            "lowSampleWarning": count < LOW_SAMPLE,
        }

    def grouped(key, order=None):
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for row in ordered:
            groups.setdefault(str(row.get(key) or "Unknown"), []).append(row)
        names = [name for name in (order or []) if name in groups]
        names.extend(sorted(name for name in groups if name not in names))
        return [r_bucket(name, groups[name]) for name in names]

    market_conditions = {
        "byVolatility": grouped("volatility", VOLATILITY_ORDER),
        "byStructure": grouped("structure", STRUCTURE_ORDER),
        "bySession": grouped("session", SESSION_ORDER),
        "byDayOfWeek": grouped("weekday", WEEKDAYS),
        "byTimeOfDay": grouped("hour", [f"{hour:02d}:00" for hour in range(24)]),
        "byWeek": grouped("week", [f"Week {week}" for week in range(1, 6)]),
        "byMonth": grouped("month"),
    }

    sl_tp_cells = []
    for cell_index, (sl_multiple, tp_multiple) in enumerate(
        (sl, tp) for sl in SL_MULTIPLES for tp in TP_MULTIPLES
    ):
        cell_values = values_at(ordered, "slTpR", cell_index)
        cell_values = cell_values[np.isfinite(cell_values)]
        if not len(cell_values):
            continue
        gains = float(cell_values[cell_values > 0].sum())
        losses = float(-cell_values[cell_values < 0].sum())
        sl_tp_cells.append(
            {
                "slAtrMultiple": sl_multiple,
                "tpAtrMultiple": tp_multiple,
                "expectancyR": round(float(cell_values.mean()), 2),
                "netReturnPercent": round(float(cell_values.sum()) * risk_percent, 2),
                "winRate": round(float(np.mean(cell_values > 0)) * 100, 1),
                "profitFactor": round(_profit_factor(gains, losses), 2),
                "trades": int(len(cell_values)),
            }
        )

    optimal_by_volatility = []
    for regime in ("Low", "Normal", "High", "Extreme"):
        rows_for_regime = [row for row in ordered if row.get("volatility") == regime]
        if len(rows_for_regime) < MIN_TRADES_FOR_OPTIMAL:
            continue
        candidates = []
        for cell_index, (sl_multiple, tp_multiple) in enumerate(
            (sl, tp) for sl in SL_MULTIPLES for tp in TP_MULTIPLES
        ):
            cell_values = values_at(rows_for_regime, "slTpR", cell_index)
            cell_values = cell_values[np.isfinite(cell_values)]
            if not len(cell_values):
                continue
            gains = float(cell_values[cell_values > 0].sum())
            losses = float(-cell_values[cell_values < 0].sum())
            candidates.append(
                {
                    "slAtrMultiple": sl_multiple,
                    "tpAtrMultiple": tp_multiple,
                    "expectancyR": round(float(cell_values.mean()), 2),
                    "netReturnPercent": round(float(cell_values.sum()) * risk_percent, 2),
                    "winRate": round(float(np.mean(cell_values > 0)) * 100, 1),
                    "profitFactor": round(_profit_factor(gains, losses), 2),
                    "trades": int(len(cell_values)),
                }
            )
        if candidates:
            best = max(candidates, key=lambda cell: cell["expectancyR"])
            optimal_by_volatility.append(
                {
                    "volatilityRegime": regime,
                    "bestSlAtr": best["slAtrMultiple"],
                    "bestTpAtr": best["tpAtrMultiple"],
                    "expectancyR": best["expectancyR"],
                    "winRate": best["winRate"],
                    "netReturnPercent": best["netReturnPercent"],
                    "trades": best["trades"],
                }
            )

    choose_rows, check_rows = _split_choose_and_check(
        [{"entry_ts": pd.Timestamp(row["entryTime"]).timestamp(), "source": row} for row in ordered]
    )
    choose_ids = {id(row["source"]) for row in choose_rows}
    factor_cells = []
    factor_count = len(ACS_STOP_FACTORS) * len(ACS_TARGET_FACTORS)
    for index in range(factor_count):
        choose_values = values_at(
            [row for row in ordered if id(row) in choose_ids], "acsFactorR", index
        )
        check_values = values_at(
            [row for row in ordered if id(row) not in choose_ids], "acsFactorR", index
        )
        stop_factor = ACS_STOP_FACTORS[index // len(ACS_TARGET_FACTORS)]
        target_factor = ACS_TARGET_FACTORS[index % len(ACS_TARGET_FACTORS)]
        factor_cells.append(
            {
                "stopFactor": stop_factor,
                "targetFactor": target_factor,
                "choose": _factor_summary(choose_values, risk_percent),
                "check": _factor_summary(check_values, risk_percent),
            }
        )
    acs_recommendation = _recommend_acs_factor(
        factor_cells, len(ordered), len(choose_rows), len(check_rows)
    )
    acs_recommendation["acsLookbackDays"] = acs_lookback_days
    acs_recommendation["afterExitCandles"] = after_exit_candles

    mae_mfe = [
        {
            "tradeId": row["tradeId"],
            "pair": row["pair"],
            "outcome": "win" if float(row["rMultiple"]) > 0 else "loss",
            "maeR": round(float(row.get("maeR") or 0.0), 2),
            "mfeR": round(float(row.get("mfeR") or 0.0), 2),
            "rMultiple": round(float(row["rMultiple"]), 2),
            "setupGrade": row.get("grade") or "N/A",
        }
        for row in ordered
    ]
    after_exit = [
        {
            key: value
            for key, value in row["hindsight"].items()
            if key != "averageCandleSize"
        } | {"pair": row["pair"]}
        for row in ordered
        if isinstance(row.get("hindsight"), dict)
    ]

    setup_grades = []
    for grade in GRADE_ORDER:
        group = [
            row for row in ordered
            if row.get("hasSignal") and row.get("grade") == grade
        ]
        if not group:
            continue
        summary = r_bucket(grade, group)
        setup_grades.append(
            {
                "grade": grade,
                "trades": summary["trades"],
                "wins": summary["wins"],
                "winRate": summary["winRate"],
                "expectancyR": summary["expectancyR"],
                "profitFactor": summary["profitFactor"],
                "netR": summary["netR"],
            }
        )

    r_values = values_at(ordered, "rMultiple")
    timestamps = [pd.Timestamp(row["entryTime"]).timestamp() for row in ordered]
    start_stamp, end_stamp = min(timestamps), max(timestamps) + 1
    edges = [start_stamp + (end_stamp - start_stamp) * index / 5 for index in range(6)]
    folds = []
    for number in range(1, 5):
        in_sample = [
            row for row, stamp in zip(ordered, timestamps) if stamp < edges[number]
        ]
        out_sample = [
            row for row, stamp in zip(ordered, timestamps)
            if edges[number] <= stamp < edges[number + 1] or number == 4 and stamp == max(timestamps)
        ]

        def period_stats(rows):
            returns = values_at(rows, "rMultiple")
            returns = returns[np.isfinite(returns)]
            return (
                round(float(returns.sum()) * risk_percent, 2),
                round(float(returns.mean()), 2) if len(returns) else 0.0,
            )

        in_return, in_expectancy = period_stats(in_sample)
        out_return, out_expectancy = period_stats(out_sample)
        folds.append(
            {
                "fold": f"Fold {number}",
                "inSamplePeriod": (
                    pd.Timestamp(edges[0], unit="s", tz="UTC").strftime("%Y-%m-%d")
                    + " to "
                    + pd.Timestamp(edges[number], unit="s", tz="UTC").strftime("%Y-%m-%d")
                ),
                "outOfSamplePeriod": (
                    pd.Timestamp(edges[number], unit="s", tz="UTC").strftime("%Y-%m-%d")
                    + " to "
                    + pd.Timestamp(edges[number + 1], unit="s", tz="UTC").strftime("%Y-%m-%d")
                ),
                "inSampleReturnPercent": in_return,
                "outOfSampleReturnPercent": out_return,
                "inSampleExpectancyR": in_expectancy,
                "outOfSampleExpectancyR": out_expectancy,
                "efficiencyRatio": round(out_expectancy / in_expectancy, 2)
                if in_expectancy > 0 and out_sample else 0.0,
            }
        )

    distribution, max_drawdown_95, ruin, p5_final = (
        _monte_carlo(r_values, risk_percent)
        if len(r_values) >= MIN_TRADES_FOR_OPTIMAL
        else ([], 0.0, 0.0, 0.0)
    )
    scored_folds = [fold for fold in folds if fold["outOfSampleExpectancyR"] != 0]
    positive_share = (
        sum(fold["outOfSampleExpectancyR"] > 0 for fold in scored_folds) / len(scored_folds)
        if scored_folds else 0.0
    )
    overall_expectancy = float(np.nanmean(r_values)) if len(r_values) else 0.0
    stability = (
        "N/A" if len(ordered) < MIN_TRADES_FOR_LABEL else
        "Robust" if overall_expectancy > 0 and positive_share >= 0.75 and p5_final > 0 else
        "Moderate" if overall_expectancy > 0 and positive_share >= 0.5 else "Fragile"
    )
    return {
        "marketConditions": market_conditions,
        "slTpOptimizer": {
            "slMultiples": SL_MULTIPLES,
            "tpMultiples": TP_MULTIPLES,
            "cells": sl_tp_cells,
            "optimalByVolatility": optimal_by_volatility,
        },
        "acsFactorRecommendation": acs_recommendation,
        "maeMfe": mae_mfe,
        "afterExitAnalysis": after_exit,
        "setupGrades": setup_grades,
        "robustness": {
            "walkForwardFolds": folds,
            "monteCarloDistribution": distribution,
            "monteCarloMaxDd95Percent": max_drawdown_95,
            "monteCarloRuinProbabilityPercent": ruin,
            "overallStabilityLabel": stability,
            "parameterStability": [],
        },
    }
