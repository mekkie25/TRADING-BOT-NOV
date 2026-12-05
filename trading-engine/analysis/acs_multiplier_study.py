"""Offline ACS stop/target research using stored candles and registered strategies.

All outputs are research-only. The study never sends orders and never changes strategy
signals or simulator behavior.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import statistics
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    List,
    Mapping,
    MutableMapping,
    Optional,
    Sequence,
    Set,
    Tuple,
)

import numpy as np
import pandas as pd

from analytics.backtest_analysis import (
    SESSION_LABELS,
    _market_structure,
    _volatility_regime,
)
from broker.costs import calculate_round_trip_commission
from data import bar_store
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction, Signal
from engine.parallel_signals import BacktestCancelled, find_signals
from engine.simulator import BacktestConfig, execution_spec_from_config
from knowledge.average_candle_range import analyze_average_candle_range
from strategies.registry import (
    STRATEGY_MODULES,
    default_variant_for,
    variants_for,
)


STOP_FACTORS = (0.5, 0.75, 1.0, 1.5, 2.0, 3.0, 4.0)
TARGET_FACTORS = (0.5, 1.0, 1.5, 2.0, 3.0, 4.0, 6.0, 8.0)
ACS_LOOKBACKS = (14, 20, 50)
INSTRUMENTS = ("EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD", "DAX", "US30", "NAS100")
TIMEFRAME = "M15"
# Optional study period. When PERIOD_START is set, each pair only studies candles from that
# date onward (PERIOD_END bounds the other side), and enough earlier candles are kept as
# warm-up so strategies and indicators see the same history they would in a full run.
# None means the whole stored history, which is the previous behaviour.
PERIOD_START: Optional[pd.Timestamp] = None
PERIOD_END: Optional[pd.Timestamp] = None
PERIOD_WARMUP_CANDLES = 5000
# Optional (strategy id, instrument) selection. None studies every pair of the chosen
# strategies and instruments, which is the previous behaviour.
PAIR_FILTER: Optional[Set[Tuple[str, str]]] = None
MIN_CHOOSE_TRADES = 100
MIN_CHECK_TRADES = 30
MIN_STABLE_NEIGHBOURS = 2
PLATEAU_EXPECTANCY_TOLERANCE_R = 0.10
BOOTSTRAP_RESAMPLES = 500
VOLATILITY_WINDOW = 500
ACS_BUCKET_MIN_HISTORY = 50
CONVERSION_RULES = {
    "USDJPY": ("USDJPY", "divide"),
    "DAX": ("EURUSD", "multiply"),
}
REPORT_DIRECTORY = Path(__file__).resolve().parents[1] / "reports"
JSON_REPORT_PATH = REPORT_DIRECTORY / "acs_multiplier_study.json"
MARKDOWN_REPORT_PATH = REPORT_DIRECTORY / "acs_multiplier_study.md"
SPEC_CACHE_PATH = Path(__file__).resolve().parents[1] / "data" / "instrument_specs_cache.json"
PARTIAL_REPORT_DIRECTORY = REPORT_DIRECTORY / "acs_partial"
SIGNAL_TIMEOUT_MINUTES = 10
INITIAL_STRATEGY_SPEED_ORDER = (
    "all_time_high",
    "ema_200_pullback",
    "first_pullback",
    "pdh_pdl_reversal",
    "session_low_reversal",
    "asia_breakout",
    "asia_fade",
    "cracker",
    "grabber",
    "grids",
    "intra_range",
    "oes",
    "orb",
    "orb_value_reversal",
    "power_ranger",
    "reversal",
    "value_area",
    "vwap",
    "ifvg",
)


@dataclass(frozen=True)
class ReplayResult:
    r_multiple: float
    exit_index: int
    exit_reason: str
    cost_fraction_r: float


@dataclass(frozen=True)
class InstrumentExecution:
    config: BacktestConfig
    execution_spec: Dict[str, Any]
    costs: Dict[str, float]
    conversion_spec: Optional[Dict[str, str]]
    quote_currency: str
    source: str


def average_candle_size_before_signal(
    candles: pd.DataFrame,
    timeframe: str,
    signal_index: int,
    lookback_candles: int,
) -> Optional[float]:
    """Return ACS from exactly N candles before the signal candle.

    The signal candle itself is excluded even though it closes at the signal timestamp.
    """
    if signal_index < 0 or signal_index >= len(candles):
        raise ValueError("signal_index is outside the supplied candles.")
    if (
        isinstance(lookback_candles, bool)
        or not isinstance(lookback_candles, int)
        or lookback_candles <= 0
    ):
        raise ValueError("lookback_candles must be a positive whole number.")

    start = signal_index - lookback_candles
    if start < 0:
        return None

    duration = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
    signal_time = pd.Timestamp(candles.iloc[signal_index]["time"]) + duration
    as_of = (signal_time - pd.Timedelta(microseconds=1)).to_pydatetime()
    report = analyze_average_candle_range(
        candles.iloc[start:signal_index],
        timeframe,
        lookback_candles,
        as_of,
    )
    if report.sample_count != lookback_candles:
        return None
    return report.average_range


def study_candles(
    symbol: str,
    timeframe: str,
    store_dir: Optional[Path] = None,
) -> pd.DataFrame:
    """Candles for the period being studied, with warm-up history kept in front of it."""
    start = PERIOD_START
    if start is not None:
        warmup = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()]) * PERIOD_WARMUP_CANDLES
        start = start - warmup
    return bar_store.load_candles(
        symbol,
        timeframe,
        store_dir=store_dir,
        start=start,
        end=PERIOD_END,
    )


def study_period_label() -> Dict[str, Any]:
    """The period this study run covers, so a saved pair says which years it used."""
    return {
        "start": PERIOD_START.date().isoformat() if PERIOD_START is not None else None,
        "end": PERIOD_END.date().isoformat() if PERIOD_END is not None else None,
        "warmupCandles": PERIOD_WARMUP_CANDLES if PERIOD_START is not None else 0,
    }


def _instrument_config(
    symbol: str,
    execution_spec: Mapping[str, Any],
    costs: Mapping[str, float],
) -> BacktestConfig:
    """Build the replay config from the backtester's execution-spec shape."""
    required = (
        "symbol",
        "quoteCurrency",
        "pipSize",
        "unitsPerLot",
        "priceValuePerUnit",
        "pipValuePerLot",
        "minimumLots",
        "lotStep",
        "maximumLots",
    )
    missing = [key for key in required if key not in execution_spec]
    if missing:
        raise ValueError(
            f"{symbol} executionSpec is missing required fields: {', '.join(missing)}."
        )
    if str(execution_spec["symbol"]).upper() != symbol.upper():
        raise ValueError(f"{symbol} executionSpec contains a different symbol.")
    quote_currency = str(execution_spec["quoteCurrency"]).upper()
    if not quote_currency:
        raise ValueError(f"{symbol} has no quote currency in executionSpec.")

    numeric_fields = {
        "pipSize": "pip_size",
        "pipValuePerLot": "pip_value_per_lot",
        "minimumLots": "minimum_lots",
        "lotStep": "lot_step",
        "maximumLots": "maximum_lots",
    }
    values: Dict[str, float] = {}
    for source_name, config_name in numeric_fields.items():
        value = execution_spec[source_name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{symbol} {source_name} must be a positive finite number.")
        number = float(value)
        if not math.isfinite(number) or number <= 0:
            raise ValueError(f"{symbol} {source_name} must be a positive finite number.")
        values[config_name] = number

    config = BacktestConfig(
        pip_size=values["pip_size"],
        pip_value_per_lot=values["pip_value_per_lot"],
        spread_pips=costs["spreadPips"],
        slippage_pips=costs["slippagePips"],
        commission_per_lot_per_side=costs["commissionPerLot"],
        minimum_lots=values["minimum_lots"],
        lot_step=values["lot_step"],
        maximum_lots=values["maximum_lots"],
        exit_mode="strategy",
        quote_currency=quote_currency,
    )
    rebuilt_spec = execution_spec_from_config(symbol, config)
    for key in required:
        expected = execution_spec[key]
        actual = rebuilt_spec[key]
        if isinstance(expected, (int, float)) and not isinstance(expected, bool):
            if not math.isclose(float(expected), float(actual), rel_tol=1e-12, abs_tol=1e-12):
                raise ValueError(
                    f"{symbol} cached executionSpec field {key} conflicts with the "
                    "backtester's execution-spec calculation."
                )
        elif expected != actual:
            raise ValueError(
                f"{symbol} cached executionSpec field {key} conflicts with the "
                "backtester's execution-spec calculation."
            )
    return config


def _read_spec_cache(cache_path: Path) -> Dict[str, Any]:
    try:
        content = cache_path.read_text(encoding="utf-8")
    except OSError as error:
        raise RuntimeError(f"Could not read instrument specification cache {cache_path}: {error}") from error
    try:
        data = json.loads(content)
    except json.JSONDecodeError as error:
        raise ValueError(f"Instrument specification cache is not valid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("Instrument specification cache must be a JSON object keyed by symbol.")
    return data


def _cached_costs(symbol: str, record: Mapping[str, Any]) -> Dict[str, float]:
    costs = record.get("costs")
    if not isinstance(costs, dict):
        raise ValueError(f"{symbol} cached specification has no costs object.")
    required = ("spreadPips", "commissionPerLot", "slippagePips")
    parsed: Dict[str, float] = {}
    for key in required:
        value = costs.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{symbol} cached cost {key} must be a finite non-negative number.")
        number = float(value)
        if not math.isfinite(number) or number < 0:
            raise ValueError(f"{symbol} cached cost {key} must be a finite non-negative number.")
        parsed[key] = number
    return parsed


def _live_backtest_config(
    symbol: str,
    costs: Mapping[str, float],
) -> Optional[BacktestConfig]:
    """Use the same live cTrader spec/config path as the backtest API when connected."""
    from api import (
        BacktestCostRequest,
        BacktestRequest,
        _simulator_config,
    )

    request = BacktestRequest(
        strategyId="asia_fade",
        riskPerTradePercent=2.0,
        pairs=[symbol],
        costs=BacktestCostRequest(
            spreadPips=costs["spreadPips"],
            commissionPerLot=costs["commissionPerLot"],
            slippagePips=costs["slippagePips"],
        ),
    )
    try:
        config, _ = _simulator_config(request, symbol)
    except RuntimeError as error:
        if "Fresh cTrader account and" in str(error):
            return None
        raise ValueError(f"Fresh cTrader specification for {symbol} is unusable: {error}") from error
    return config


def _resolve_instrument_execution(
    symbol: str,
    cache: Mapping[str, Any],
) -> InstrumentExecution:
    normalized = symbol.upper()
    record = cache.get(normalized)
    if not isinstance(record, dict):
        raise ValueError(f"No cached cTrader specification is available for {normalized}.")
    costs = _cached_costs(normalized, record)
    cached_execution_spec = record.get("executionSpec")
    if not isinstance(cached_execution_spec, dict):
        raise ValueError(f"{normalized} cached specification has no executionSpec object.")

    quote_currency = str(record.get("quoteCurrency", "")).upper()
    if not quote_currency:
        raise ValueError(f"{normalized} cached specification has no quote currency.")
    if str(cached_execution_spec.get("quoteCurrency", "")).upper() != quote_currency:
        raise ValueError(f"{normalized} cached quote currency conflicts with executionSpec.")

    live_config = _live_backtest_config(normalized, costs)
    if live_config is None:
        config = _instrument_config(normalized, cached_execution_spec, costs)
        source = "cache"
    else:
        if live_config.quote_currency.upper() != quote_currency:
            raise ValueError(
                f"{normalized} live cTrader quote currency conflicts with the cached currency."
            )
        config = replace(
            live_config,
            spread_pips=costs["spreadPips"],
            commission_per_lot_per_side=costs["commissionPerLot"],
            slippage_pips=costs["slippagePips"],
            quote_to_usd_rate_at=None,
            conversion_symbol=None,
            conversion_operation=None,
            conversion_rate_timing=None,
        )
        source = "cTrader"

    conversion_spec = record.get("currencyConversion")
    if conversion_spec is not None:
        if not isinstance(conversion_spec, dict):
            raise ValueError(f"{normalized} currencyConversion must be an object or null.")
        if (
            str(conversion_spec.get("quoteCurrency", "")).upper() != quote_currency
            or str(conversion_spec.get("accountCurrency", "")).upper() != "USD"
            or conversion_spec.get("operation") not in ("divide", "multiply")
            or not isinstance(conversion_spec.get("symbol"), str)
        ):
            raise ValueError(f"{normalized} currencyConversion block is incomplete or inconsistent.")
    elif quote_currency != "USD":
        raise ValueError(
            f"{normalized} quote currency {quote_currency} has no cached currencyConversion block."
        )

    execution_spec = execution_spec_from_config(normalized, config)
    if source == "cache":
        for key, cached_value in cached_execution_spec.items():
            if key not in execution_spec:
                continue
            actual_value = execution_spec[key]
            if isinstance(cached_value, (int, float)) and not isinstance(cached_value, bool):
                if not math.isclose(
                    float(cached_value), float(actual_value), rel_tol=1e-12, abs_tol=1e-12
                ):
                    raise ValueError(
                        f"{normalized} cached executionSpec field {key} is inconsistent."
                    )
            elif cached_value != actual_value:
                raise ValueError(
                    f"{normalized} cached executionSpec field {key} is inconsistent."
                )

    return InstrumentExecution(
        config=config,
        execution_spec=execution_spec,
        costs=costs,
        conversion_spec=conversion_spec,
        quote_currency=quote_currency,
        source=source,
    )


def _conversion_lookup(
    symbol: str,
    store_dir: Optional[Path] = None,
    conversion_spec: Optional[Mapping[str, Any]] = None,
) -> Optional[Callable[[datetime], Optional[float]]]:
    """Use only the last completed stored M1 conversion candle at each timestamp."""
    if conversion_spec is None:
        rule = CONVERSION_RULES.get(symbol.upper())
        if rule is None:
            return None
        conversion_symbol, operation = rule
    else:
        conversion_symbol = conversion_spec.get("symbol")
        operation = conversion_spec.get("operation")
        if not isinstance(conversion_symbol, str) or operation not in ("divide", "multiply"):
            raise ValueError(f"{symbol} has an invalid currencyConversion block.")
    candles = bar_store.load_m1(conversion_symbol, store_dir=store_dir)
    if candles.empty:
        raise ValueError(f"No stored {conversion_symbol} candles are available for conversion.")

    times = (
        pd.to_datetime(candles["time"], utc=True)
        .dt.tz_localize(None)
        .to_numpy(dtype="datetime64[ns]")
    )
    completed_at = times + np.timedelta64(1, "m")
    closes = pd.to_numeric(candles["close"], errors="coerce").to_numpy(dtype=float)

    def rate_at(timestamp: datetime) -> Optional[float]:
        stamp = pd.Timestamp(timestamp)
        stamp = stamp.tz_localize("UTC") if stamp.tzinfo is None else stamp.tz_convert("UTC")
        comparison_time = stamp.tz_convert("UTC").tz_localize(None).to_datetime64()
        index = int(np.searchsorted(completed_at, comparison_time, side="right")) - 1
        if index < 0 or not math.isfinite(float(closes[index])) or closes[index] <= 0:
            return None
        price = float(closes[index])
        return 1.0 / price if operation == "divide" else price

    return rate_at


def _config_with_conversion(
    execution: InstrumentExecution,
    store_dir: Optional[Path],
) -> BacktestConfig:
    if execution.conversion_spec is None:
        return execution.config
    conversion_rate_at = _conversion_lookup(
        execution.execution_spec["symbol"],
        store_dir,
        execution.conversion_spec,
    )
    if conversion_rate_at is None:
        raise ValueError(
            f"{execution.execution_spec['symbol']} currency conversion is unavailable."
        )
    conversion_spec = execution.conversion_spec
    return replace(
        execution.config,
        quote_to_usd_rate_at=conversion_rate_at,
        quote_currency=execution.quote_currency,
        conversion_symbol=conversion_spec["symbol"],
        conversion_operation=conversion_spec["operation"],
        conversion_rate_timing=conversion_spec.get("rateTiming"),
    )


def effective_stop_distance(
    direction: Direction,
    entry_price: float,
    average_candle_size: float,
    stop_factor: float,
    stop_mode: str,
    structural_stop_price: Optional[float] = None,
) -> Tuple[Optional[float], bool]:
    """Return the candidate stop distance and whether an ACS floor moved it."""
    if average_candle_size <= 0 or stop_factor <= 0:
        raise ValueError("ACS and stop_factor must be positive.")
    floor_distance = average_candle_size * stop_factor
    if stop_mode == "acs":
        return floor_distance, False
    if stop_mode not in ("structural", "structural_acs_floor"):
        raise ValueError(f"Unsupported stop mode: {stop_mode}.")
    if structural_stop_price is None:
        return None, False
    if direction == Direction.BUY:
        if structural_stop_price >= entry_price:
            return None, False
        structural_distance = entry_price - structural_stop_price
    else:
        if structural_stop_price <= entry_price:
            return None, False
        structural_distance = structural_stop_price - entry_price
    if stop_mode == "structural":
        return structural_distance, False
    return max(structural_distance, floor_distance), floor_distance > structural_distance


def _replay_path(
    direction: Direction,
    entry_mid: float,
    stop_distance: float,
    target_distance: float,
    candles: pd.DataFrame,
    entry_index: int,
    config: BacktestConfig,
    timeframe: str,
) -> ReplayResult:
    """Replay one candidate stop/target with the simulator's gap and stop-first rules."""
    if entry_index < 0 or entry_index >= len(candles):
        raise ValueError("entry_index is outside the supplied candles.")
    if stop_distance <= 0 or target_distance <= 0:
        raise ValueError("Stop and target distances must be positive.")

    open_ = candles["open"].to_numpy(dtype=float)[entry_index:]
    high = candles["high"].to_numpy(dtype=float)[entry_index:]
    low = candles["low"].to_numpy(dtype=float)[entry_index:]
    close = candles["close"].to_numpy(dtype=float)[entry_index:]
    if not len(open_):
        raise ValueError("The trade has no entry candle.")

    half_spread = config.spread_pips * config.pip_size / 2
    if direction == Direction.BUY:
        stop_price = entry_mid - stop_distance
        target_price = entry_mid + target_distance
        open_quote, high_quote, low_quote = open_ - half_spread, high - half_spread, low - half_spread
        stop_gap, target_gap = open_quote <= stop_price, open_quote >= target_price
        stop_hit, target_hit = low_quote <= stop_price, high_quote >= target_price
        quote_to_mid = half_spread
        sign = 1.0
    else:
        stop_price = entry_mid + stop_distance
        target_price = entry_mid - target_distance
        open_quote, high_quote, low_quote = open_ + half_spread, high + half_spread, low + half_spread
        stop_gap, target_gap = open_quote >= stop_price, open_quote <= target_price
        stop_hit, target_hit = high_quote >= stop_price, low_quote <= target_price
        quote_to_mid = -half_spread
        sign = -1.0

    any_event = stop_gap | target_gap | stop_hit | target_hit
    if any_event.any():
        offset = int(np.argmax(any_event))
        absolute_exit_index = entry_index + offset
        if stop_gap[offset]:
            exit_mid, exit_reason = float(open_[offset]), "stop_loss_gap"
            exit_time = pd.Timestamp(candles.iloc[absolute_exit_index]["time"]).to_pydatetime()
        elif target_gap[offset]:
            exit_mid, exit_reason = float(open_[offset]), "take_profit_gap"
            exit_time = pd.Timestamp(candles.iloc[absolute_exit_index]["time"]).to_pydatetime()
        elif stop_hit[offset] and target_hit[offset]:
            exit_mid, exit_reason = stop_price + quote_to_mid, "stop_loss_both_touched"
            exit_time = (
                pd.Timestamp(candles.iloc[absolute_exit_index]["time"])
                + pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
            ).to_pydatetime()
        elif stop_hit[offset]:
            exit_mid, exit_reason = stop_price + quote_to_mid, "stop_loss"
            exit_time = (
                pd.Timestamp(candles.iloc[absolute_exit_index]["time"])
                + pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
            ).to_pydatetime()
        else:
            exit_mid, exit_reason = target_price + quote_to_mid, "take_profit"
            exit_time = (
                pd.Timestamp(candles.iloc[absolute_exit_index]["time"])
                + pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
            ).to_pydatetime()
    else:
        absolute_exit_index = len(candles) - 1
        exit_mid, exit_reason = float(close[-1]), "end_of_data"
        exit_time = (
            pd.Timestamp(candles.iloc[absolute_exit_index]["time"])
            + pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
        ).to_pydatetime()

    entry_time = pd.Timestamp(candles.iloc[entry_index]["time"]).to_pydatetime()
    pip_value = config.pip_value_per_lot
    commission = calculate_round_trip_commission(1.0, config.commission_per_lot_per_side)
    gross_quote = sign * (exit_mid - entry_mid) / config.pip_size * pip_value
    costs_quote = (config.spread_pips + 2 * config.slippage_pips) * pip_value
    nominal_risk_quote = stop_distance / config.pip_size * pip_value
    entry_rate = 1.0
    exit_rate = 1.0
    if config.quote_to_usd_rate_at is not None:
        entry_rate_value = config.quote_to_usd_rate_at(entry_time)
        exit_rate_value = config.quote_to_usd_rate_at(exit_time)
        if entry_rate_value is None:
            raise ValueError(
                f"No completed conversion candle was available at entry time {entry_time.isoformat()}."
            )
        if exit_rate_value is None:
            raise ValueError(
                f"No completed conversion candle was available at exit time {exit_time.isoformat()}."
            )
        entry_rate, exit_rate = float(entry_rate_value), float(exit_rate_value)

    net_pnl = gross_quote * exit_rate - costs_quote * exit_rate - commission
    risk_cash = (
        nominal_risk_quote
        + (config.spread_pips / 2 + 2 * config.slippage_pips) * pip_value
    ) * entry_rate + commission
    total_cost_cash = costs_quote * exit_rate + commission
    if risk_cash <= 0:
        raise ValueError("Calculated trade risk must be positive.")
    return ReplayResult(
        r_multiple=net_pnl / risk_cash,
        exit_index=absolute_exit_index,
        exit_reason=exit_reason,
        cost_fraction_r=total_cost_cash / risk_cash,
    )


def split_choose_and_check(
    rows: Sequence[Mapping[str, Any]],
) -> Tuple[List[Mapping[str, Any]], List[Mapping[str, Any]]]:
    """Sort by entry time, then reserve the last 30 percent for checking."""
    ordered = sorted(rows, key=lambda row: row["entry_ts"])
    choose_count = int(len(ordered) * 0.70)
    return ordered[:choose_count], ordered[choose_count:]


def _bootstrap_interval(values: Sequence[float], seed_text: str) -> Optional[List[float]]:
    data = np.asarray(values, dtype=float)
    data = data[np.isfinite(data)]
    if len(data) == 0:
        return None
    digest = hashlib.sha256(seed_text.encode("utf-8")).digest()
    seed = int.from_bytes(digest[:8], "big")
    rng = np.random.default_rng(seed)
    samples = rng.integers(0, len(data), size=(BOOTSTRAP_RESAMPLES, len(data)))
    means = data[samples].mean(axis=1)
    low, high = np.percentile(means, [2.5, 97.5])
    return [round(float(low), 6), round(float(high), 6)]


def _metrics(rows: Sequence[Mapping[str, Any]], seed_text: str) -> Dict[str, Any]:
    values = np.asarray([float(row["r_multiple"]) for row in rows], dtype=float)
    values = values[np.isfinite(values)]
    costs = np.asarray([float(row["cost_fraction_r"]) for row in rows], dtype=float)
    costs = costs[np.isfinite(costs)]
    count = len(values)
    gains = float(values[values > 0].sum())
    losses = float(-values[values < 0].sum())
    profit_factor = gains / losses if losses > 0 else (None if gains == 0 else None)
    cumulative = np.concatenate(([0.0], np.cumsum(values)))
    drawdown = np.maximum.accumulate(cumulative) - cumulative
    return {
        "trades": int(count),
        "winRatePct": round(float(np.mean(values > 0) * 100), 2) if count else None,
        "expectancyR": round(float(values.mean()), 6) if count else None,
        "profitFactorR": round(float(profit_factor), 6) if profit_factor is not None else None,
        "profitFactorNote": (
            "No losing trades; profit factor has no finite value."
            if count and losses == 0 and gains > 0
            else None
        ),
        "netR": round(float(values.sum()), 6) if count else 0.0,
        "maxDrawdownR": round(float(drawdown.max()), 6) if count else 0.0,
        "averageCostFractionR": round(float(costs.mean()), 6) if len(costs) else None,
        "structuralFloorChangedTrades": int(sum(bool(row.get("floor_changed")) for row in rows)),
        "expectancyConfidenceInterval95R": _bootstrap_interval(values, seed_text),
    }


def _walk_forward(rows: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """Use the existing five-block expanding walk-forward layout, reporting R only."""
    if not rows:
        return []
    stamps = [int(row["entry_ts"]) for row in rows]
    start, end = min(stamps), max(stamps) + 1
    if end <= start:
        return []
    edges = [start + (end - start) * index / 5 for index in range(6)]
    folds = []
    for fold_number in range(1, 5):
        training = [row for row in rows if row["entry_ts"] < edges[fold_number]]
        checking = [
            row for row in rows
            if edges[fold_number] <= row["entry_ts"]
            and row["entry_ts"] < edges[fold_number + 1]
        ]
        train_values = [float(row["r_multiple"]) for row in training]
        check_values = [float(row["r_multiple"]) for row in checking]
        folds.append(
            {
                "fold": fold_number,
                "trainingTrades": len(train_values),
                "checkTrades": len(check_values),
                "trainingExpectancyR": (
                    round(float(np.mean(train_values)), 6) if train_values else None
                ),
                "checkExpectancyR": (
                    round(float(np.mean(check_values)), 6) if check_values else None
                ),
                "checkNetR": round(float(np.sum(check_values)), 6) if check_values else 0.0,
            }
        )
    return folds


def _make_cell(
    key: Tuple[int, str, float, float],
    rows: Sequence[Mapping[str, Any]],
    label: str,
) -> Dict[str, Any]:
    ordered = sorted(rows, key=lambda row: row["entry_ts"])
    choose, check = split_choose_and_check(ordered)
    lookback, stop_mode, stop_factor, target_factor = key
    choose_metrics = _metrics(choose, f"{label}:{key}:choose")
    check_metrics = _metrics(check, f"{label}:{key}:check")
    all_metrics = _metrics(ordered, f"{label}:{key}:all")
    choose_status = "LOW SAMPLE" if choose_metrics["trades"] < MIN_CHOOSE_TRADES else "SAMPLE OK"
    check_status = "LOW SAMPLE" if check_metrics["trades"] < MIN_CHECK_TRADES else "SAMPLE OK"
    return {
        "acsLookbackCandles": lookback,
        "stopMode": stop_mode,
        "stopFactor": stop_factor,
        "targetFactor": target_factor,
        "all": all_metrics,
        "choose": choose_metrics,
        "check": check_metrics,
        "chooseStatus": choose_status,
        "checkStatus": check_status,
        "walkForward": _walk_forward(ordered),
    }


def _recommend(cells: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Select a positive, adequately sampled plateau, never a lone peak."""
    by_series: Dict[Tuple[int, str], List[Dict[str, Any]]] = {}
    for cell in cells:
        by_series.setdefault((cell["acsLookbackCandles"], cell["stopMode"]), []).append(cell)

    stable_candidates: List[Dict[str, Any]] = []
    for series_cells in by_series.values():
        for cell in series_cells:
            choose, check = cell["choose"], cell["check"]
            if choose["trades"] < MIN_CHOOSE_TRADES:
                cell["recommendationStatus"] = "LOW SAMPLE: choose period needs 100 trades."
                continue
            if check["trades"] < MIN_CHECK_TRADES:
                cell["recommendationStatus"] = "LOW SAMPLE: check period needs 30 trades."
                continue
            if choose["expectancyR"] is None or choose["expectancyR"] <= 0:
                cell["recommendationStatus"] = "Choose-period expectancy is not positive."
                continue
            if check["expectancyR"] is None or check["expectancyR"] <= 0:
                cell["recommendationStatus"] = "Check-period expectancy is not positive."
                continue

            neighbours = [
                other for other in series_cells
                if other is not cell
                and abs(STOP_FACTORS.index(other["stopFactor"]) - STOP_FACTORS.index(cell["stopFactor"])) <= 1
                and abs(TARGET_FACTORS.index(other["targetFactor"]) - TARGET_FACTORS.index(cell["targetFactor"])) <= 1
                and other["choose"]["trades"] >= MIN_CHOOSE_TRADES
                and other["check"]["trades"] >= MIN_CHECK_TRADES
                and other["choose"]["expectancyR"] is not None
                and other["check"]["expectancyR"] is not None
                and other["check"]["expectancyR"] > 0
                and abs(other["choose"]["expectancyR"] - choose["expectancyR"])
                <= PLATEAU_EXPECTANCY_TOLERANCE_R
            ]
            cell["stableNeighbourCount"] = len(neighbours)
            if len(neighbours) < MIN_STABLE_NEIGHBOURS:
                cell["recommendationStatus"] = "No stable positive neighbouring area."
                continue
            cell["recommendationStatus"] = "PLATEAU CANDIDATE"
            stable_candidates.append(cell)

    if not stable_candidates:
        return None
    best = max(
        stable_candidates,
        key=lambda cell: (
            cell["stableNeighbourCount"],
            cell["choose"]["expectancyR"],
            cell["check"]["expectancyR"],
        ),
    )
    return {
        "acsLookbackCandles": best["acsLookbackCandles"],
        "stopMode": best["stopMode"],
        "stopFactor": best["stopFactor"],
        "targetFactor": best["targetFactor"],
        "choose": best["choose"],
        "check": best["check"],
        "stableNeighbourCount": best["stableNeighbourCount"],
        "sentence": (
            f"Test {best['stopFactor']} ACS for the stop and {best['targetFactor']} ACS "
            "for the target; this nearby factor area was positive in both time periods."
        ),
    }


def _acs_bucket(acs_history: np.ndarray, signal_index: int, acs_value: float) -> str:
    history = acs_history[:signal_index]
    history = history[np.isfinite(history)]
    if len(history) < ACS_BUCKET_MIN_HISTORY:
        return "Unknown"
    low_cut, high_cut = np.quantile(history, [1 / 3, 2 / 3])
    if acs_value <= low_cut:
        return "Low"
    if acs_value <= high_cut:
        return "Normal"
    return "High"


def _base_signal_entries(
    signals: Mapping[datetime, Signal],
    candles: pd.DataFrame,
    timeframe: str,
) -> List[Dict[str, Any]]:
    duration = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()])
    closes = {
        int((pd.Timestamp(stamp) + duration).timestamp()): index
        for index, stamp in enumerate(pd.to_datetime(candles["time"], utc=True))
    }
    ranges = (candles["high"] - candles["low"]).to_numpy(dtype=float)
    close_values = candles["close"].to_numpy(dtype=float)
    acs20 = pd.Series(ranges).rolling(window=20, min_periods=1).mean().to_numpy()
    entries = []
    for signal_time, signal in signals.items():
        close_stamp = pd.Timestamp(signal_time)
        signal_index = closes.get(int(close_stamp.timestamp()))
        if signal_index is None or signal_index + 1 >= len(candles):
            continue
        session = getattr(signal, "session", "Unknown")
        entries.append(
            {
                "signal": signal,
                "signal_index": signal_index,
                "entry_index": signal_index + 1,
                "entry_ts": int(pd.Timestamp(candles.iloc[signal_index + 1]["time"]).timestamp()),
                "entry_mid": float(candles.iloc[signal_index + 1]["open"]),
                "volatility_regime": _volatility_regime(acs20, signal_index),
                "market_structure": _market_structure(
                    close_values,
                    ranges,
                    acs20,
                    signal_index,
                ),
                "session": SESSION_LABELS.get(session, session),
            }
        )
    entries.sort(key=lambda row: row["entry_ts"])
    return entries


def _replay_signal_set(
    entries: Sequence[Mapping[str, Any]],
    candles: pd.DataFrame,
    timeframe: str,
    config: BacktestConfig,
    acs_by_index: Mapping[int, float],
    stop_mode: str,
    stop_factor: float,
    target_factor: float,
    absolute_structural_target: bool = False,
) -> List[Dict[str, Any]]:
    """Replay all signals in time order, reapplying one-open-position gating per cell."""
    outcomes: List[Dict[str, Any]] = []
    last_exit_index = -1
    for entry in entries:
        signal_index = int(entry["signal_index"])
        entry_index = int(entry["entry_index"])
        if signal_index < last_exit_index:
            continue
        acs_value = acs_by_index.get(signal_index)
        if acs_value is None or not math.isfinite(acs_value) or acs_value <= 0:
            continue
        signal = entry["signal"]
        direction = signal.direction
        entry_mid = float(entry["entry_mid"])
        stop_distance, floor_changed = effective_stop_distance(
            direction,
            entry_mid,
            acs_value,
            stop_factor,
            stop_mode,
            getattr(signal, "structural_stop_price", None),
        )
        if stop_distance is None:
            continue

        if absolute_structural_target:
            target_price = getattr(signal, "structural_target_price", None)
            if target_price is None:
                continue
            if direction == Direction.BUY:
                target_distance = float(target_price) - entry_mid
            else:
                target_distance = entry_mid - float(target_price)
            if target_distance <= 0:
                continue
        else:
            target_distance = acs_value * target_factor

        result = _replay_path(
            direction,
            entry_mid,
            stop_distance,
            target_distance,
            candles,
            entry_index,
            config,
            timeframe,
        )
        if not math.isfinite(result.r_multiple):
            continue
        last_exit_index = result.exit_index
        outcomes.append(
            {
                "entry_ts": int(entry["entry_ts"]),
                "signal_index": signal_index,
                "entry_index": entry_index,
                "exit_index": result.exit_index,
                "exitReason": result.exit_reason,
                "r_multiple": result.r_multiple,
                "cost_fraction_r": result.cost_fraction_r,
                "floor_changed": floor_changed,
                "volatility_regime": entry["volatility_regime"],
                "session": entry["session"],
                "market_structure": entry["market_structure"],
                "acs_bucket": entry.get("acs_bucket", "Unknown"),
            }
        )
    return outcomes


def _grid_keys() -> Iterable[Tuple[int, str, float, float]]:
    for lookback in ACS_LOOKBACKS:
        for stop_mode in ("acs", "structural_acs_floor"):
            for stop_factor in STOP_FACTORS:
                for target_factor in TARGET_FACTORS:
                    yield lookback, stop_mode, stop_factor, target_factor


def _grid_analysis(
    entries: Sequence[Mapping[str, Any]],
    candles: pd.DataFrame,
    timeframe: str,
    config: BacktestConfig,
    acs_series: Mapping[int, np.ndarray],
    label: str,
) -> Tuple[List[Dict[str, Any]], Dict[Tuple[int, str, float, float], List[Dict[str, Any]]]]:
    cells: List[Dict[str, Any]] = []
    outcomes_by_key: Dict[Tuple[int, str, float, float], List[Dict[str, Any]]] = {}
    prepared: Dict[int, Tuple[List[Dict[str, Any]], Dict[int, float]]] = {}

    for lookback in ACS_LOOKBACKS:
        acs_values = acs_series[lookback]
        entries_for_lookback = []
        acs_by_index: Dict[int, float] = {}
        for entry in entries:
            signal_index = int(entry["signal_index"])
            acs_value = float(acs_values[signal_index])
            if not math.isfinite(acs_value) or acs_value <= 0:
                continue
            copied = dict(entry)
            copied["acs_bucket"] = _acs_bucket(acs_values, signal_index, acs_value)
            entries_for_lookback.append(copied)
            acs_by_index[signal_index] = acs_value
        prepared[lookback] = (entries_for_lookback, acs_by_index)

    for lookback, stop_mode, stop_factor, target_factor in _grid_keys():
        entries_for_lookback, acs_by_index = prepared[lookback]
        outcomes = _replay_signal_set(
            entries_for_lookback,
            candles,
            timeframe,
            config,
            acs_by_index,
            stop_mode,
            stop_factor,
            target_factor,
        )
        key = (lookback, stop_mode, stop_factor, target_factor)
        outcomes_by_key[key] = outcomes
        cells.append(_make_cell(key, outcomes, label))
    _recommend(cells)
    return cells, outcomes_by_key


def _condition_recommendations(
    outcomes_by_key: Mapping[Tuple[int, str, float, float], Sequence[Mapping[str, Any]]],
    pair_recommendation: Optional[Dict[str, Any]],
    strategy_recommendation: Optional[Dict[str, Any]],
    label: str,
) -> List[Dict[str, Any]]:
    dimensions = ("volatility_regime", "session", "market_structure", "acs_bucket")
    recommendations = []
    for dimension in dimensions:
        values = sorted(
            {
                str(row[dimension])
                for rows in outcomes_by_key.values()
                for row in rows
            }
        )
        for value in values:
            cells = [
                _make_cell(
                    key,
                    [row for row in rows if str(row[dimension]) == value],
                    f"{label}:{dimension}:{value}",
                )
                for key, rows in outcomes_by_key.items()
            ]
            condition_recommendation = _recommend(cells)
            if condition_recommendation is not None:
                chosen = condition_recommendation
                source_level = "condition"
            elif pair_recommendation is not None:
                chosen = pair_recommendation
                source_level = "pair"
            elif strategy_recommendation is not None:
                chosen = strategy_recommendation
                source_level = "strategy"
            else:
                chosen = None
                source_level = "none"
            recommendations.append(
                {
                    "dimension": dimension,
                    "condition": value,
                    "sourceLevel": source_level,
                    "recommendation": chosen,
                    "cells": cells,
                    "sentence": (
                        chosen["sentence"]
                        if chosen is not None
                        else "No factor survived the check period."
                    ),
                }
            )
    return recommendations


def _strategy_variants() -> List[Tuple[str, Optional[str]]]:
    selected = []
    for strategy_id in STRATEGY_MODULES:
        declared = variants_for(strategy_id)
        selected.extend(
            (strategy_id, variant)
            for variant in (declared or [default_variant_for(strategy_id)])
        )
    return selected


def _structural_baseline(
    entries: Sequence[Mapping[str, Any]],
    candles: pd.DataFrame,
    config: BacktestConfig,
    seed_text: str,
) -> Dict[str, Any]:
    baseline_entries = [
        entry for entry in entries
        if getattr(entry["signal"], "structural_stop_price", None) is not None
    ]
    baseline_acs = {
        int(entry["signal_index"]): 1.0
        for entry in baseline_entries
    }
    baseline_rows = _replay_signal_set(
        baseline_entries,
        candles,
        TIMEFRAME,
        config,
        baseline_acs,
        "structural",
        1.0,
        1.0,
        absolute_structural_target=True,
    )
    return _metrics(baseline_rows, seed_text)


def _strategy_baseline(
    entries: Sequence[Mapping[str, Any]],
    candles: pd.DataFrame,
    config: BacktestConfig,
    seed_text: str,
) -> Dict[str, Any]:
    """Replay each signal's configured stop/target once, preserving one-open-trade gating."""
    outcomes: List[Dict[str, Any]] = []
    last_exit_index = -1
    skipped_setups = 0
    for entry in entries:
        signal_index = int(entry["signal_index"])
        if signal_index < last_exit_index:
            continue
        signal = entry["signal"]
        direction = signal.direction
        entry_mid = float(entry["entry_mid"])
        stop_mode = getattr(signal, "sl_mode", "volatility_scaled")
        target_mode = getattr(signal, "tp_mode", "volatility_scaled")

        if stop_mode == "structural":
            structural_stop = getattr(signal, "structural_stop_price", None)
            if structural_stop is None:
                skipped_setups += 1
                continue
            stop_distance = (
                entry_mid - float(structural_stop)
                if direction == Direction.BUY
                else float(structural_stop) - entry_mid
            )
        else:
            stop_distance = getattr(signal, "stop_distance", None)
            if stop_distance is None and getattr(signal, "stop_loss_price", None) is not None:
                stop_loss_price = float(signal.stop_loss_price)
                stop_distance = (
                    entry_mid - stop_loss_price
                    if direction == Direction.BUY
                    else stop_loss_price - entry_mid
                )

        if target_mode == "structural":
            structural_target = getattr(signal, "structural_target_price", None)
            if structural_target is None:
                skipped_setups += 1
                continue
            target_distance = (
                float(structural_target) - entry_mid
                if direction == Direction.BUY
                else entry_mid - float(structural_target)
            )
        else:
            target_distance = getattr(signal, "target_distance", None)
            if target_distance is None and getattr(signal, "take_profit_price", None) is not None:
                take_profit_price = float(signal.take_profit_price)
                target_distance = (
                    take_profit_price - entry_mid
                    if direction == Direction.BUY
                    else entry_mid - take_profit_price
                )

        if (
            stop_distance is None
            or target_distance is None
            or not math.isfinite(float(stop_distance))
            or not math.isfinite(float(target_distance))
            or float(stop_distance) <= 0
            or float(target_distance) <= 0
        ):
            skipped_setups += 1
            continue

        replay = _replay_path(
            direction,
            entry_mid,
            float(stop_distance),
            float(target_distance),
            candles,
            int(entry["entry_index"]),
            config,
            TIMEFRAME,
        )
        if not math.isfinite(replay.r_multiple):
            skipped_setups += 1
            continue
        last_exit_index = replay.exit_index
        outcomes.append(
            {
                "entry_ts": int(entry["entry_ts"]),
                "r_multiple": replay.r_multiple,
                "cost_fraction_r": replay.cost_fraction_r,
            }
        )

    metrics = _metrics(outcomes, seed_text)
    metrics["skippedSetups"] = skipped_setups
    return metrics


def _validate_strategy_inputs(
    strategy_id: str,
    variant: Optional[str],
    parameters: Optional[Mapping[str, Any]],
) -> None:
    settings = parameters or {}
    if strategy_id == "all_time_high" and not any(
        settings.get(name) is not None
        for name in ("ath_price", "all_time_high")
    ):
        raise ValueError(
            "all_time_high requires ath_price or all_time_high; no level is configured."
        )
    if strategy_id == "all_time_high" and variant == "weekly_r1_no_volume_fade":
        if settings.get("weekly_r1") is None:
            raise ValueError(
                "all_time_high weekly_r1_no_volume_fade requires weekly_r1; "
                "no level is configured."
            )


def _strategy_baseline_entries(
    symbol: str,
    strategy_id: str,
    variant: Optional[str],
    candles: pd.DataFrame,
    workers: Optional[int],
    signals: Optional[Mapping[datetime, Signal]] = None,
) -> List[Dict[str, Any]]:
    parameters = (
        {"sl_mode": "structural", "tp_mode": "structural"}
        if strategy_id == "asia_fade" and variant == "sweep_reclaim"
        else None
    )
    _validate_strategy_inputs(strategy_id, variant, parameters)
    if signals is None:
        signals = find_signals(
            candles,
            strategy_id,
            TIMEFRAME,
            variant,
            symbol,
            workers=workers,
            use_cache=True,
            parameters=parameters,
        )
    return _base_signal_entries(signals, candles, TIMEFRAME)


def _asia_fade_entries(
    symbol: str,
    candles: pd.DataFrame,
    workers: Optional[int],
) -> List[Dict[str, Any]]:
    return _strategy_baseline_entries(
        symbol,
        "asia_fade",
        "sweep_reclaim",
        candles,
        workers,
    )


def run_baseline_matrix(
    symbols: Sequence[str] = INSTRUMENTS,
    workers: Optional[int] = None,
    store_dir: Optional[Path] = None,
    spec_cache_path: Path = SPEC_CACHE_PATH,
    print_lines: bool = True,
    signal_cache: Optional[
        MutableMapping[Tuple[str, Optional[str], str], Mapping[datetime, Signal]]
    ] = None,
) -> Dict[str, Any]:
    """Print one default-variant baseline per registry strategy and cached instrument."""
    cache = _read_spec_cache(spec_cache_path)
    results: List[Dict[str, Any]] = []
    failures: List[Dict[str, Any]] = []
    skipped_instruments: List[Dict[str, Any]] = []
    strategy_defaults = [
        (strategy_id, default_variant_for(strategy_id))
        for strategy_id in STRATEGY_MODULES
    ]

    executions: Dict[str, Tuple[InstrumentExecution, BacktestConfig, pd.DataFrame]] = {}
    for symbol in symbols:
        normalized = symbol.upper()
        try:
            execution = _resolve_instrument_execution(normalized, cache)
            config = _config_with_conversion(execution, store_dir)
            candles = bar_store.load_candles(normalized, TIMEFRAME, store_dir=store_dir)
            if candles.empty:
                raise ValueError(f"No stored {TIMEFRAME} candles are available for {normalized}.")
            executions[normalized] = (execution, config, candles)
        except (FileNotFoundError, RuntimeError, ValueError) as error:
            failure = {
                "instrument": normalized,
                "specSource": "unavailable" if normalized not in cache else "cache",
                "reason": str(error),
            }
            skipped_instruments.append(failure)
            failures.append(failure)

    for symbol, (execution, config, candles) in executions.items():
        for strategy_id, variant in strategy_defaults:
            try:
                parameters = (
                    {"sl_mode": "structural", "tp_mode": "structural"}
                    if strategy_id == "asia_fade" and variant == "sweep_reclaim"
                    else None
                )
                _validate_strategy_inputs(strategy_id, variant, parameters)
                signals = find_signals(
                    candles,
                    strategy_id,
                    TIMEFRAME,
                    variant,
                    symbol,
                    workers=workers,
                    use_cache=True,
                    parameters=parameters,
                )
                if signal_cache is not None:
                    signal_cache[(strategy_id, variant, symbol)] = signals
                entries = _base_signal_entries(signals, candles, TIMEFRAME)
                metrics = _strategy_baseline(
                    entries,
                    candles,
                    config,
                    f"baseline:{strategy_id}:{variant}:{symbol}",
                )
                row = {
                    "strategy": strategy_id,
                    "variant": variant,
                    "instrument": symbol,
                    "specSource": execution.source,
                    "signalCount": len(entries),
                    "baseline": metrics,
                    "thin": metrics["trades"] < 150,
                    "failure": None,
                }
            except (FileNotFoundError, RuntimeError, ValueError) as error:
                row = {
                    "strategy": strategy_id,
                    "variant": variant,
                    "instrument": symbol,
                    "specSource": execution.source,
                    "signalCount": 0,
                    "baseline": _metrics([], f"baseline:{strategy_id}:{variant}:{symbol}"),
                    "thin": True,
                    "failure": str(error),
                }
                failures.append(
                    {
                        "strategy": strategy_id,
                        "variant": variant,
                        "instrument": symbol,
                        "specSource": execution.source,
                        "reason": str(error),
                    }
                )
            results.append(row)

    if print_lines:
        for row in results:
            baseline = row["baseline"]
            variant_text = f"/{row['variant']}" if row["variant"] else ""
            status = " THIN (<150 trades)" if row["thin"] else ""
            failure_text = f" FAILED: {row['failure']}" if row["failure"] else ""
            trades = "N/A" if row["failure"] else str(baseline["trades"])
            win_rate = "N/A" if row["failure"] else str(baseline["winRatePct"])
            expectancy = "N/A" if row["failure"] else str(baseline["expectancyR"])
            print(
                f"BASELINE {row['strategy']}{variant_text} {row['instrument']}: "
                f"trades={trades}, win_rate={win_rate}%, expectancy_R={expectancy}"
                f"{status}{failure_text}",
                flush=True,
            )
        for item in skipped_instruments:
            print(
                f"BASELINE FAILED {item['instrument']}: {item['reason']}",
                flush=True,
            )
    return _json_safe(
        {
            "results": results,
            "failures": failures,
            "skippedInstruments": skipped_instruments,
        }
    )


def _strategy_summary_lines(
    recommendations: Sequence[Mapping[str, Any]],
    failures: Sequence[Mapping[str, Any]] = (),
) -> List[Dict[str, str]]:
    by_strategy: Dict[str, List[Mapping[str, Any]]] = {}
    for item in recommendations:
        by_strategy.setdefault(str(item["strategy"]), []).append(item)

    summaries = []
    for strategy_id in STRATEGY_MODULES:
        items = by_strategy.get(strategy_id, [])
        plateau_items = [
            item for item in items
            if item.get("recommendation") is not None
        ]
        if plateau_items:
            best = max(
                plateau_items,
                key=lambda item: (
                    item["recommendation"]["stableNeighbourCount"],
                    item["recommendation"]["check"]["expectancyR"],
                    item["recommendation"]["choose"]["expectancyR"],
                ),
            )
            recommendation = best["recommendation"]
            line = (
                f"{strategy_id}: best plateau found in {best['variant'] or 'default'} "
                f"(lookback {recommendation['acsLookbackCandles']}, "
                f"stop {recommendation['stopFactor']} ACS, "
                f"target {recommendation['targetFactor']} ACS; "
                f"check expectancy {recommendation['check']['expectancyR']}R)."
            )
        else:
            reason_counts: Dict[str, int] = {}
            for item in items:
                for cell in item.get("cells", []):
                    reason = str(cell.get("recommendationStatus", "No factor survived."))
                    reason_counts[reason] = reason_counts.get(reason, 0) + 1
            if reason_counts:
                reason = max(reason_counts, key=reason_counts.get)
                line = f"{strategy_id}: no recommendation ({reason})."
            else:
                strategy_failures = [
                    item for item in failures
                    if item.get("strategy") == strategy_id
                ]
                if strategy_failures:
                    reasons = sorted({str(item["reason"]) for item in strategy_failures})
                    line = (
                        f"{strategy_id}: no recommendation (grid unavailable: "
                        f"{'; '.join(reasons)})."
                    )
                else:
                    line = f"{strategy_id}: no recommendation (no successful grid results)."
        summaries.append({"strategy": strategy_id, "summary": line})
    return summaries


def _study_pair(
    symbol: str,
    strategy_id: str,
    variant: Optional[str],
    candles: pd.DataFrame,
    config: BacktestConfig,
    execution: InstrumentExecution,
    workers: Optional[int],
    precomputed_signals: Optional[Mapping[datetime, Signal]] = None,
) -> Tuple[Dict[str, Any], Dict[Tuple[str, Optional[str], Tuple[int, str, float, float]], List[Dict[str, Any]]]]:
    entries = _strategy_baseline_entries(
        symbol,
        strategy_id,
        variant,
        candles,
        workers,
        precomputed_signals,
    )
    acs_series: Dict[int, np.ndarray] = {}
    prefix = np.concatenate(
        ([0.0], np.cumsum((candles["high"] - candles["low"]).to_numpy(dtype=float)))
    )
    for lookback in ACS_LOOKBACKS:
        values = np.full(len(candles), np.nan)
        for index in range(lookback, len(candles)):
            values[index] = (prefix[index] - prefix[index - lookback]) / lookback
        acs_series[lookback] = values
        for entry in entries:
            signal_index = int(entry["signal_index"])
            verified = average_candle_size_before_signal(
                candles,
                TIMEFRAME,
                signal_index,
                lookback,
            )
            if verified is not None and not math.isclose(
                verified,
                float(values[signal_index]),
                rel_tol=1e-10,
                abs_tol=1e-10,
            ):
                raise RuntimeError("ACS helper and cached candle calculation disagree.")

    cells, outcomes_by_key = _grid_analysis(
        entries,
        candles,
        TIMEFRAME,
        config,
        acs_series,
        f"{strategy_id}:{variant}:{symbol}",
    )
    pair_recommendation = _recommend(cells)

    baseline = None
    if strategy_id == "asia_fade" and variant == "sweep_reclaim":
        baseline = _structural_baseline(
            entries,
            candles,
            config,
            f"baseline:{symbol}:{strategy_id}:{variant}",
        )

    info = {
        "instrument": symbol,
        "specSource": execution.source,
        "strategy": strategy_id,
        "variant": variant,
        "timeframe": TIMEFRAME,
        "dataStart": pd.Timestamp(candles.iloc[0]["time"]).isoformat() if len(candles) else None,
        "dataEnd": pd.Timestamp(candles.iloc[-1]["time"]).isoformat() if len(candles) else None,
        "candleCount": int(len(candles)),
        "executionSpec": execution.execution_spec,
        "currencyConversion": execution.conversion_spec,
        "costs": {
            "spreadPips": execution.costs["spreadPips"],
            "commissionPerLot": execution.costs["commissionPerLot"],
            "slippagePips": execution.costs["slippagePips"],
        },
        "conversion": {
            "quoteCurrency": config.quote_currency,
            "conversionSymbol": config.conversion_symbol,
            "conversionOperation": config.conversion_operation,
        },
        "signalCount": len(entries),
        "baselineStructural": baseline,
        "cells": cells,
        "recommendation": pair_recommendation,
        "recommendationSentence": (
            pair_recommendation["sentence"]
            if pair_recommendation is not None
            else "No factor survived the check period."
        ),
        "conditionRecommendations": _condition_recommendations(
            outcomes_by_key,
            pair_recommendation,
            None,
            f"{strategy_id}:{variant}:{symbol}",
        ),
    }
    pooled = {
        (strategy_id, variant, key): rows
        for key, rows in outcomes_by_key.items()
    }
    return info, pooled


def _strategy_parameters(
    strategy_id: str,
    variant: Optional[str],
) -> Optional[Dict[str, str]]:
    if strategy_id == "asia_fade" and variant == "sweep_reclaim":
        return {"sl_mode": "structural", "tp_mode": "structural"}
    return None


def _partial_file_path(
    directory: Path,
    strategy_id: str,
    variant: Optional[str],
    symbol: str,
) -> Path:
    variant_name = variant or "default"
    return directory / f"{strategy_id}_{variant_name}_{symbol}.json"


def _write_partial_result(path: Path, record: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    temporary_path.write_text(
        json.dumps(_json_safe(dict(record)), indent=2, allow_nan=False),
        encoding="utf-8",
    )
    temporary_path.replace(path)


def _load_partial_result(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        record = json.load(handle)
    if not isinstance(record, dict):
        raise ValueError(f"{path.name} must contain a JSON object.")
    return record


def _ordered_strategy_ids(
    strategy_ids: Sequence[str],
    partial_directory: Path,
) -> List[str]:
    initial_rank = {
        strategy_id: index
        for index, strategy_id in enumerate(INITIAL_STRATEGY_SPEED_ORDER)
    }
    observed_durations: Dict[str, List[float]] = {}
    if partial_directory.exists():
        for path in partial_directory.glob("*.json"):
            try:
                record = _load_partial_result(path)
                duration = float(record.get("elapsedSeconds"))
                strategy_id = str(record["strategy"])
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
            if math.isfinite(duration) and strategy_id in strategy_ids:
                observed_durations.setdefault(strategy_id, []).append(duration)

    def order_key(strategy_id: str) -> Tuple[bool, bool, float, int]:
        durations = observed_durations.get(strategy_id, [])
        return (
            strategy_id == "ifvg",
            not durations,
            statistics.median(durations) if durations else float(initial_rank.get(strategy_id, 999)),
            initial_rank.get(strategy_id, 999),
        )

    return sorted(strategy_ids, key=order_key)


def _partial_pooled_outcomes(
    records: Sequence[Mapping[str, Any]],
) -> Dict[
    Tuple[str, Optional[str], Tuple[int, str, float, float]],
    List[Dict[str, Any]],
]:
    pooled: Dict[
        Tuple[str, Optional[str], Tuple[int, str, float, float]],
        List[Dict[str, Any]],
    ] = {}
    for record in records:
        if record.get("status") != "complete":
            continue
        strategy_id = str(record["strategy"])
        variant = record.get("variant")
        for item in record.get("pooledOutcomes", []):
            key_values = item["key"]
            key = (
                int(key_values[0]),
                str(key_values[1]),
                float(key_values[2]),
                float(key_values[3]),
            )
            pooled.setdefault((strategy_id, variant, key), []).extend(item["rows"])
    return pooled


def _top_check_cells(results: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    candidates = []
    for result in results:
        for cell in result.get("cells", []):
            choose = cell.get("choose", {})
            check = cell.get("check", {})
            expectancy = check.get("expectancyR")
            if (
                choose.get("trades", 0) < MIN_CHOOSE_TRADES
                or check.get("trades", 0) < MIN_CHECK_TRADES
                or expectancy is None
                or not math.isfinite(float(expectancy))
            ):
                continue
            candidates.append(
                {
                    "strategy": result["strategy"],
                    "variant": result.get("variant"),
                    "instrument": result["instrument"],
                    "acsLookbackCandles": cell["acsLookbackCandles"],
                    "stopMode": cell["stopMode"],
                    "stopFactor": cell["stopFactor"],
                    "targetFactor": cell["targetFactor"],
                    "chooseTrades": choose["trades"],
                    "checkTrades": check["trades"],
                    "checkExpectancyR": expectancy,
                }
            )
    return sorted(
        candidates,
        key=lambda item: item["checkExpectancyR"],
        reverse=True,
    )[:5]


def run_incremental_study(
    symbols: Sequence[str] = INSTRUMENTS,
    strategies: Optional[Sequence[Tuple[str, Optional[str]]]] = None,
    workers: Optional[int] = None,
    store_dir: Optional[Path] = None,
    report_directory: Optional[Path] = REPORT_DIRECTORY,
    partial_directory: Optional[Path] = None,
    spec_cache_path: Path = SPEC_CACHE_PATH,
    include_all_variants: bool = False,
    signal_timeout_minutes: float = SIGNAL_TIMEOUT_MINUTES,
) -> Dict[str, Any]:
    """Run each strategy/instrument pair independently and persist it before continuing."""
    if not math.isfinite(signal_timeout_minutes) or signal_timeout_minutes <= 0:
        raise ValueError("signal_timeout_minutes must be a positive finite number.")
    partial_directory = partial_directory or (
        report_directory / "acs_partial"
        if report_directory is not None
        else PARTIAL_REPORT_DIRECTORY
    )
    if strategies is not None:
        selected_pairs = list(strategies)
    elif include_all_variants:
        selected_pairs = _strategy_variants()
    else:
        selected_pairs = [
            (strategy_id, default_variant_for(strategy_id))
            for strategy_id in STRATEGY_MODULES
        ]
    strategy_ids = _ordered_strategy_ids(
        list(dict.fromkeys(strategy_id for strategy_id, _ in selected_pairs)),
        partial_directory,
    )
    variants_by_strategy: Dict[str, List[Optional[str]]] = {}
    for strategy_id, variant in selected_pairs:
        variants_by_strategy.setdefault(strategy_id, []).append(variant)

    records: List[Dict[str, Any]] = []
    cache = _read_spec_cache(spec_cache_path)
    for strategy_id in strategy_ids:
        for variant in variants_by_strategy[strategy_id]:
            for symbol in symbols:
                normalized = symbol.upper()
                if PAIR_FILTER is not None and (strategy_id, normalized) not in PAIR_FILTER:
                    continue
                partial_path = _partial_file_path(
                    partial_directory, strategy_id, variant, normalized
                )
                if partial_path.exists():
                    try:
                        record = _load_partial_result(partial_path)
                    except (OSError, ValueError, json.JSONDecodeError) as error:
                        record = {
                            "strategy": strategy_id,
                            "variant": variant,
                            "instrument": normalized,
                            "status": "failed",
                            "elapsedSeconds": 0.0,
                            "tradesFound": None,
                            "reason": f"Invalid saved partial result: {error}",
                        }
                    records.append(record)
                    print(
                        f"PAIR SKIP strategy={strategy_id} instrument={normalized} "
                        f"elapsed_seconds={record.get('elapsedSeconds', 0)} "
                        f"trades_found={record.get('tradesFound', 'unknown')} "
                        f"status={record.get('status', 'unknown')}",
                        flush=True,
                    )
                    continue

                pair_started = time.monotonic()
                print(
                    f"PAIR START strategy={strategy_id} instrument={normalized} "
                    "elapsed_seconds=0 trades_found=pending",
                    flush=True,
                )
                record: Dict[str, Any] = {
                    "strategy": strategy_id,
                    "variant": variant,
                    "instrument": normalized,
                    "status": "failed",
                    "elapsedSeconds": 0.0,
                    "tradesFound": None,
                }
                try:
                    execution = _resolve_instrument_execution(normalized, cache)
                    config = _config_with_conversion(execution, store_dir)
                    candles = study_candles(normalized, TIMEFRAME, store_dir=store_dir)
                    if candles.empty:
                        raise ValueError(
                            f"No stored {TIMEFRAME} candles are available for {normalized}."
                        )
                    record["studyPeriod"] = study_period_label()
                    record["acsLookbacksCandles"] = list(ACS_LOOKBACKS)
                    record["specSource"] = execution.source
                    record["costs"] = execution.costs
                    parameters = _strategy_parameters(strategy_id, variant)
                    _validate_strategy_inputs(strategy_id, variant, parameters)

                    signal_started = time.monotonic()
                    signal_deadline = signal_started + signal_timeout_minutes * 60
                    try:
                        signals = find_signals(
                            candles,
                            strategy_id,
                            TIMEFRAME,
                            variant,
                            normalized,
                            workers=workers,
                            use_cache=True,
                            parameters=parameters,
                            should_cancel=lambda: time.monotonic() >= signal_deadline,
                        )
                    except BacktestCancelled as error:
                        if time.monotonic() < signal_deadline:
                            raise RuntimeError(
                                "Signal discovery was cancelled before its timeout."
                            ) from error
                        raise TimeoutError(
                            f"TIMEOUT after {signal_timeout_minutes:g} minutes"
                        ) from error
                    if time.monotonic() >= signal_deadline:
                        raise TimeoutError(
                            f"TIMEOUT after {signal_timeout_minutes:g} minutes"
                        )

                    entries = _base_signal_entries(signals, candles, TIMEFRAME)
                    record["tradesFound"] = len(entries)
                    baseline = _strategy_baseline(
                        entries,
                        candles,
                        config,
                        f"baseline:{strategy_id}:{variant}:{normalized}",
                    )
                    info, pooled = _study_pair(
                        normalized,
                        strategy_id,
                        variant,
                        candles,
                        config,
                        execution,
                        workers,
                        signals,
                    )
                    info["baseline"] = baseline
                    record["result"] = info
                    record["pooledOutcomes"] = [
                        {
                            "key": list(key[2]),
                            "rows": _json_safe(rows),
                        }
                        for key, rows in pooled.items()
                    ]
                    record["status"] = "complete"
                except TimeoutError as error:
                    record["status"] = "timeout"
                    record["reason"] = str(error)
                except Exception as error:
                    record["status"] = "failed"
                    record["reason"] = f"{type(error).__name__}: {error}"
                record["elapsedSeconds"] = round(time.monotonic() - pair_started, 3)
                _write_partial_result(partial_path, record)
                records.append(record)
                print(
                    f"PAIR FINISH strategy={strategy_id} instrument={normalized} "
                    f"elapsed_seconds={record['elapsedSeconds']} "
                    f"trades_found={record.get('tradesFound', 'unknown')} "
                    f"status={record['status']}"
                    + (f" reason={record['reason']}" if record.get("reason") else ""),
                    flush=True,
                )

    completed_records = [record for record in records if record.get("status") == "complete"]
    results = [record["result"] for record in completed_records]
    failures = [
        {
            "strategy": record["strategy"],
            "variant": record.get("variant"),
            "instrument": record["instrument"],
            "specSource": record.get("specSource", "unavailable"),
            "reason": record.get("reason", "Pair did not complete."),
            "status": record.get("status"),
            "elapsedSeconds": record.get("elapsedSeconds"),
            "tradesFound": record.get("tradesFound"),
        }
        for record in records
        if record.get("status") != "complete"
    ]
    skipped_instruments = []
    seen_failed_instruments = set()
    for failure in failures:
        instrument = failure["instrument"]
        if instrument in seen_failed_instruments:
            continue
        seen_failed_instruments.add(instrument)
        skipped_instruments.append(
            {
                "instrument": instrument,
                "specSource": failure["specSource"],
                "reason": failure["reason"],
            }
        )

    baseline_results = []
    for record in records:
        if record.get("variant") != default_variant_for(record["strategy"]):
            continue
        baseline = (
            record.get("result", {}).get("baseline")
            if record.get("status") == "complete"
            else None
        )
        baseline = baseline or _metrics(
            [], f"baseline:{record['strategy']}:{record.get('variant')}:{record['instrument']}"
        )
        baseline_results.append(
            {
                "strategy": record["strategy"],
                "variant": record.get("variant"),
                "instrument": record["instrument"],
                "specSource": record.get("specSource", "unavailable"),
                "signalCount": record.get("tradesFound", 0) or 0,
                "baseline": baseline,
                "thin": baseline["trades"] < 150,
                "failure": record.get("reason"),
            }
        )

    pooled_outcomes = _partial_pooled_outcomes(records)
    strategy_recommendations = []
    for (strategy_id, variant, _), in_strategy in _group_pooled_outcomes(
        pooled_outcomes
    ).items():
        cells = [
            _make_cell(key, rows, f"strategy:{strategy_id}:{variant}")
            for key, rows in in_strategy.items()
        ]
        recommendation = _recommend(cells)
        strategy_recommendations.append(
            {
                "strategy": strategy_id,
                "variant": variant,
                "recommendation": recommendation,
                "sentence": (
                    recommendation["sentence"]
                    if recommendation is not None
                    else "No factor survived the check period."
                ),
                "cells": cells,
            }
        )

    result: Dict[str, Any] = {
        "label": "Prototype - unverified",
        "exportedAtUtc": datetime.now(timezone.utc).isoformat(),
        "timeframe": TIMEFRAME,
        "strategyVariantMode": (
            "all declared variants" if include_all_variants else "default variants only"
        ),
        "signalTimeoutMinutes": signal_timeout_minutes,
        "costsByInstrument": {
            record["instrument"]: record["costs"]
            for record in records
            if record.get("costs") is not None
        },
        "grid": {
            "stopFactorsAcs": list(STOP_FACTORS),
            "targetFactorsAcs": list(TARGET_FACTORS),
            "acsLookbacksCandles": list(ACS_LOOKBACKS),
            "stopModes": ["acs", "structural_acs_floor"],
            "choosePercent": 70,
            "checkPercent": 30,
            "minimumChooseTrades": MIN_CHOOSE_TRADES,
            "minimumCheckTrades": MIN_CHECK_TRADES,
            "minimumStableNeighbours": MIN_STABLE_NEIGHBOURS,
            "neighbourExpectancyToleranceR": PLATEAU_EXPECTANCY_TOLERANCE_R,
            "bootstrapResamples": BOOTSTRAP_RESAMPLES,
        },
        "conditionDefinitions": {
            "volatilityRegime": "Uses the existing backtest analysis labels from the prior 500 completed rolling-ACS readings.",
            "session": "Uses the session recorded on the strategy signal.",
            "marketStructure": "Uses the existing backtest analysis trending/ranging/breakout labels through the signal candle.",
            "acsBucket": "Low/normal/high thirds of this instrument's own prior valid ACS history; at least 50 readings are required.",
        },
        "comparisonReference": _comparison_reference(),
        "baselineMatrix": {
            "results": baseline_results,
            "failures": failures,
            "skippedInstruments": skipped_instruments,
        },
        "skippedInstruments": skipped_instruments,
        "failures": failures,
        "timedOutPairs": [
            failure for failure in failures if failure["status"] == "timeout"
        ],
        "failedPairs": [
            failure for failure in failures if failure["status"] == "failed"
        ],
        "results": results,
        "strategyRecommendations": strategy_recommendations,
        "strategySummaries": _strategy_summary_lines(strategy_recommendations, failures),
        "topCheckCells": _top_check_cells(results),
        "pairProgress": [
            {
                "strategy": record["strategy"],
                "variant": record.get("variant"),
                "instrument": record["instrument"],
                "status": record.get("status"),
                "elapsedSeconds": record.get("elapsedSeconds"),
                "tradesFound": record.get("tradesFound"),
                "reason": record.get("reason"),
            }
            for record in records
        ],
        "assumptions": [
            "ACS is the mean high-minus-low range of exactly N completed M15 candles strictly before the signal candle.",
            "Signals are found once per strategy, variant, and instrument; each grid cell replays those entries in time order.",
            "A later signal is skipped while the prior candidate trade remains open; a signal on the exit candle may be taken after that exit.",
            "If a candle opens through a stop or target, it fills at the open; if both levels are touched inside one candle, the stop is counted first.",
            "Unfinished trades close at the last available candle close. No candles are written to the reports.",
            "The signal-discovery timeout applies per pair; timeout cleanup only stops worker processes created by that pair's signal search.",
            "Completed pair files under reports/acs_partial are reused on rerun and are not recalculated.",
            "Instrument specifications and costs are sourced from the local cache or the backtester's live cTrader spec path; the source is recorded per instrument.",
        ],
    }

    result["pairCounts"] = {
        "completed": len(completed_records),
        "timedOut": len(result["timedOutPairs"]),
        "failed": len(result["failedPairs"]),
    }
    if report_directory is not None:
        _write_reports(result, report_directory)
    return _json_safe(result)


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating,)):
        return float(value) if math.isfinite(float(value)) else None
    if isinstance(value, (np.bool_,)):
        return bool(value)
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    return value


def _comparison_reference() -> Dict[str, Any]:
    return {
        "strategy": "asia_fade",
        "variant": "sweep_reclaim",
        "stopAndTargetMode": "structural",
        "timeframe": TIMEFRAME,
        "instrument": "EURUSD",
        "trades": 245,
        "winRatePct": 17.6,
        "expectancyR": -0.47,
    }


def _baseline_result(
    symbol: str,
    execution: InstrumentExecution,
    config: BacktestConfig,
    candles: pd.DataFrame,
    workers: Optional[int],
) -> Dict[str, Any]:
    entries = _asia_fade_entries(symbol, candles, workers)
    baseline = _structural_baseline(
        entries,
        candles,
        config,
        f"baseline:{symbol}:asia_fade:sweep_reclaim",
    )
    return {
        "instrument": symbol,
        "strategy": "asia_fade",
        "variant": "sweep_reclaim",
        "timeframe": TIMEFRAME,
        "specSource": execution.source,
        "executionSpec": execution.execution_spec,
        "currencyConversion": execution.conversion_spec,
        "costs": execution.costs,
        "signalCount": len(entries),
        "baselineStructural": baseline,
        "dataStart": pd.Timestamp(candles.iloc[0]["time"]).isoformat() if len(candles) else None,
        "dataEnd": pd.Timestamp(candles.iloc[-1]["time"]).isoformat() if len(candles) else None,
        "candleCount": int(len(candles)),
    }


def run_baseline(
    symbols: Sequence[str] = ("EURUSD",),
    workers: Optional[int] = None,
    store_dir: Optional[Path] = None,
    spec_cache_path: Path = SPEC_CACHE_PATH,
) -> Dict[str, Any]:
    """Run only the Asia Fade structural baseline, without calculating any ACS grid."""
    cache = _read_spec_cache(spec_cache_path)
    result: Dict[str, Any] = {
        "label": "Prototype - unverified",
        "timeframe": TIMEFRAME,
        "comparisonReference": _comparison_reference(),
        "results": [],
        "skippedInstruments": [],
        "failures": [],
    }
    for symbol in symbols:
        normalized = symbol.upper()
        source = "cache" if normalized in cache else "unavailable"
        try:
            execution = _resolve_instrument_execution(normalized, cache)
            source = execution.source
            config = _config_with_conversion(execution, store_dir)
            candles = bar_store.load_candles(normalized, TIMEFRAME, store_dir=store_dir)
            if candles.empty:
                raise ValueError(f"No stored {TIMEFRAME} candles are available for {normalized}.")
            result["results"].append(
                _baseline_result(normalized, execution, config, candles, workers)
            )
        except (FileNotFoundError, RuntimeError, ValueError) as error:
            failure = {
                "instrument": normalized,
                "specSource": source,
                "reason": str(error),
            }
            result["skippedInstruments"].append(failure)
            result["failures"].append(failure)
    return _json_safe(result)


def run_study(
    symbols: Sequence[str] = INSTRUMENTS,
    strategies: Optional[Sequence[Tuple[str, Optional[str]]]] = None,
    workers: Optional[int] = None,
    store_dir: Optional[Path] = None,
    report_directory: Optional[Path] = REPORT_DIRECTORY,
    spec_cache_path: Path = SPEC_CACHE_PATH,
    baseline_check_symbols: Sequence[str] = (),
    baseline_matrix: Optional[Mapping[str, Any]] = None,
    precomputed_signals: Optional[
        Mapping[Tuple[str, Optional[str], str], Mapping[datetime, Signal]]
    ] = None,
) -> Dict[str, Any]:
    """Run all configured variants on stored M15 candles and optionally write reports."""
    started_at = datetime.now(timezone.utc)
    cache = _read_spec_cache(spec_cache_path)
    result: Dict[str, Any] = {
        "label": "Prototype - unverified",
        "exportedAtUtc": started_at.isoformat(),
        "timeframe": TIMEFRAME,
        "costsByInstrument": {},
        "grid": {
            "stopFactorsAcs": list(STOP_FACTORS),
            "targetFactorsAcs": list(TARGET_FACTORS),
            "acsLookbacksCandles": list(ACS_LOOKBACKS),
            "stopModes": ["acs", "structural_acs_floor"],
            "choosePercent": 70,
            "checkPercent": 30,
            "minimumChooseTrades": MIN_CHOOSE_TRADES,
            "minimumCheckTrades": MIN_CHECK_TRADES,
            "minimumStableNeighbours": MIN_STABLE_NEIGHBOURS,
            "neighbourExpectancyToleranceR": PLATEAU_EXPECTANCY_TOLERANCE_R,
            "bootstrapResamples": BOOTSTRAP_RESAMPLES,
        },
        "conditionDefinitions": {
            "volatilityRegime": "Uses the existing backtest analysis labels from the prior 500 completed rolling-ACS readings.",
            "session": "Uses the session recorded on the strategy signal.",
            "marketStructure": "Uses the existing backtest analysis trending/ranging/breakout labels through the signal candle.",
            "acsBucket": "Low/normal/high thirds of this instrument's own prior valid ACS history; at least 50 readings are required.",
        },
        "comparisonReference": _comparison_reference(),
        "baselineMatrix": (
            _json_safe(dict(baseline_matrix))
            if baseline_matrix is not None
            else {"results": [], "failures": [], "skippedInstruments": []}
        ),
        "skippedInstruments": [],
        "failures": [],
        "results": [],
        "strategyRecommendations": [],
        "assumptions": [
            "ACS is the mean high-minus-low range of exactly N completed M15 candles strictly before the signal candle.",
            "Signals are found once per strategy, variant, and instrument; each grid cell then replays those entries in time order.",
            "A later signal is skipped while the prior candidate trade remains open; a signal on the exit candle may be taken after that exit.",
            "If a candle opens through a stop or target, it fills at the open; if both levels are touched inside one candle, the stop is counted first.",
            "Unfinished trades close at the last available candle close. No candles are written to the reports.",
            "This is offline analysis only. It does not place orders or modify strategy or simulator behavior.",
            "Fresh cTrader specifications are preferred; cached specifications are used only when the backtester's live spec path is disconnected.",
            "Instrument specifications and costs are sourced from the local cache or the backtester's live cTrader spec path; the source is recorded per instrument.",
            "Optional baseline-only conversion checks do not run the ACS grid for those instruments.",
        ],
    }

    available_executions: Dict[str, Tuple[InstrumentExecution, BacktestConfig]] = {}
    strategy_variants = _strategy_variants() if strategies is None else list(strategies)
    for symbol in symbols:
        normalized = symbol.upper()
        source = "cache" if normalized in cache else "unavailable"
        try:
            execution = _resolve_instrument_execution(normalized, cache)
            source = execution.source
            config = _config_with_conversion(execution, store_dir)
            available_executions[normalized] = (execution, config)
            result["costsByInstrument"][normalized] = execution.costs
        except (FileNotFoundError, RuntimeError, ValueError) as error:
            failure = {
                "instrument": normalized,
                "specSource": source,
                "reason": str(error),
            }
            result["skippedInstruments"].append(failure)
            result["failures"].append(failure)

    pooled_outcomes: Dict[
        Tuple[str, Optional[str], Tuple[int, str, float, float]],
        List[Dict[str, Any]],
    ] = {}
    if available_executions:
        for symbol, (execution, config) in available_executions.items():
            try:
                candles = bar_store.load_candles(
                    symbol,
                    TIMEFRAME,
                    store_dir=store_dir,
                )
                if candles.empty:
                    raise ValueError(f"No stored {TIMEFRAME} candles are available for {symbol}.")
            except (FileNotFoundError, ValueError) as error:
                failure = {
                    "instrument": symbol,
                    "specSource": execution.source,
                    "reason": str(error),
                }
                result["skippedInstruments"].append(failure)
                result["failures"].append(failure)
                continue

            for strategy_id, variant in strategy_variants:
                try:
                    info, pooled = _study_pair(
                        symbol,
                        strategy_id,
                        variant,
                        candles,
                        config,
                        execution,
                        workers,
                        (
                            precomputed_signals.get((strategy_id, variant, symbol))
                            if precomputed_signals is not None
                            else None
                        ),
                    )
                except (FileNotFoundError, RuntimeError, ValueError) as error:
                    result["failures"].append(
                        {
                            "instrument": symbol,
                            "specSource": execution.source,
                            "strategy": strategy_id,
                            "variant": variant,
                            "reason": str(error),
                        }
                    )
                    continue
                result["results"].append(info)
                for key, rows in pooled.items():
                    pooled_outcomes.setdefault(key, []).extend(rows)

        strategy_recommendations = {}
        for (strategy_id, variant, _), in_strategy in _group_pooled_outcomes(pooled_outcomes).items():
            cells = [
                _make_cell(key, rows, f"strategy:{strategy_id}:{variant}")
                for key, rows in in_strategy.items()
            ]
            recommendation = _recommend(cells)
            strategy_recommendations[(strategy_id, variant)] = recommendation
            result["strategyRecommendations"].append(
                {
                    "strategy": strategy_id,
                    "variant": variant,
                    "recommendation": recommendation,
                    "sentence": (
                        recommendation["sentence"]
                        if recommendation is not None
                        else "No factor survived the check period."
                    ),
                    "cells": cells,
                }
            )
        for item in result["results"]:
            strategy_key = (item["strategy"], item["variant"])
            strategy_recommendation = strategy_recommendations.get(strategy_key)
            for condition in item["conditionRecommendations"]:
                if condition["sourceLevel"] == "none" and strategy_recommendation is not None:
                    condition["sourceLevel"] = "strategy"
                    condition["recommendation"] = strategy_recommendation
                    condition["sentence"] = strategy_recommendation["sentence"]

    result["strategySummaries"] = _strategy_summary_lines(
        result["strategyRecommendations"],
        result["failures"],
    )

    if baseline_check_symbols:
        baseline_report = run_baseline(
            symbols=baseline_check_symbols,
            workers=workers,
            store_dir=store_dir,
            spec_cache_path=spec_cache_path,
        )
        result["baselineChecks"] = baseline_report["results"]
        result["costsByInstrument"].update(
            {
                item["instrument"]: item["costs"]
                for item in baseline_report["results"]
            }
        )
        result["skippedInstruments"].extend(baseline_report["skippedInstruments"])
        result["failures"].extend(baseline_report["failures"])

    if report_directory is not None:
        _write_reports(result, report_directory)
    return _json_safe(result)


def _group_pooled_outcomes(
    outcomes: Mapping[
        Tuple[str, Optional[str], Tuple[int, str, float, float]],
        List[Dict[str, Any]],
    ],
) -> Dict[Tuple[str, Optional[str], str], Dict[Tuple[int, str, float, float], List[Dict[str, Any]]]]:
    grouped: Dict[
        Tuple[str, Optional[str], str],
        Dict[Tuple[int, str, float, float], List[Dict[str, Any]]],
    ] = {}
    for (strategy_id, variant, key), rows in outcomes.items():
        grouped.setdefault((strategy_id, variant, "all"), {})[key] = rows
    return grouped


def _write_reports(result: Mapping[str, Any], report_directory: Path) -> None:
    report_directory.mkdir(parents=True, exist_ok=True)
    json_path = report_directory / "acs_multiplier_study.json"
    markdown_path = report_directory / "acs_multiplier_study.md"
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(_json_safe(dict(result)), handle, indent=2, allow_nan=False)

    costs_by_instrument = result.get("costsByInstrument", {})
    cost_summary = "; ".join(
        f"{symbol}: spread {costs['spreadPips']} pips, "
        f"commission ${costs['commissionPerLot']} per lot per side, "
        f"slippage {costs['slippagePips']} pips"
        for symbol, costs in sorted(costs_by_instrument.items())
    ) or "No instrument costs were available."
    lines = [
        "# ACS multiplier study",
        "",
        "**Prototype - unverified.** This is offline research, not proven performance.",
        "",
        f"Exported: {result['exportedAtUtc']}",
        "",
        "## Settings",
        "",
        f"- Timeframe: {result['timeframe']}",
        f"- Strategy variants: {result.get('strategyVariantMode', 'all configured variants')}; "
        f"signal discovery timeout: {result.get('signalTimeoutMinutes', 'not recorded')} minutes per pair.",
        f"- Costs (from instrument spec cache): {cost_summary}.",
        f"- ACS lookbacks: {', '.join(str(value) for value in result['grid']['acsLookbacksCandles'])} completed candles.",
        f"- Grid: {len(result['grid']['stopFactorsAcs'])} stop factors x {len(result['grid']['targetFactorsAcs'])} target factors; both ACS and structural-stop-with-ACS-floor modes.",
        f"- Choose/check split: first {result['grid']['choosePercent']}% by time / last {result['grid']['checkPercent']}% by time.",
        "",
        "## Instrument specifications",
        "",
        "| Instrument | Spec source | Status | Reason |",
        "|---|---|---|---|",
    ]
    processed = {
        item["instrument"]: (item.get("specSource", "unknown"), "GRID COMPLETE")
        for item in result["results"]
    }
    for item in result.get("baselineChecks", []):
        processed.setdefault(
            item["instrument"],
            (item.get("specSource", "unknown"), "BASELINE ONLY"),
        )
    for item in result["skippedInstruments"]:
        lines.append(
            f"| {item['instrument']} | {item.get('specSource', 'unavailable')} | "
            f"SKIPPED / FAILED | {item['reason'].replace('|', '/')} |"
        )
    for symbol, (source, status) in sorted(processed.items()):
        lines.append(f"| {symbol} | {source} | {status} | See result tables. |")
    if not result["skippedInstruments"] and not processed:
        lines.append("| None | unavailable | NOT RUN | No instrument was selected. |")

    reference = result["comparisonReference"]
    baseline_result = next(
        (
            item for item in result["results"]
            if item.get("instrument") == reference["instrument"]
            and item.get("strategy") == reference["strategy"]
            and item.get("variant") == reference["variant"]
            and item.get("baselineStructural") is not None
        ),
        None,
    )
    if baseline_result is not None:
        baseline = baseline_result["baselineStructural"]
        comparison_lines = [
            f"EURUSD structural baseline: {baseline['trades']} trades, "
            f"{baseline['winRatePct']}% wins, {baseline['expectancyR']}R expectancy "
            f"(spec source: {baseline_result.get('specSource', 'unknown')}).",
            f"Supplied reference: about {reference['trades']} trades, "
            f"{reference['winRatePct']}% wins, {reference['expectancyR']}R expectancy.",
        ]
    else:
        comparison_lines = [
            "The structural baseline has not been run in this report.",
            f"Supplied EURUSD reference: about {reference['trades']} trades, "
            f"{reference['winRatePct']}% wins, {reference['expectancyR']}R expectancy.",
        ]
    for check in result.get("baselineChecks", []):
        conversion = check.get("currencyConversion")
        conversion_note = ""
        if conversion:
            conversion_note = (
                f"; conversion {conversion['operation']} using {conversion['symbol']} "
                f"at the {conversion['rateTiming']}"
            )
        baseline = check["baselineStructural"]
        comparison_lines.append(
            f"{check['instrument']} baseline-only check: {baseline['trades']} trades, "
            f"{baseline['winRatePct']}% wins, {baseline['expectancyR']}R expectancy "
            f"(spec source: {check.get('specSource', 'unknown')}{conversion_note})."
        )

    lines.extend(
        [
            "",
            "## Baseline comparison",
            "",
            *comparison_lines,
            "",
            "## Strategy and instrument baselines",
            "",
            "| Strategy | Variant | Instrument | Trades | Win rate | Expectancy R | Status |",
            "|---|---|---|---:|---:|---:|---|",
        ]
    )
    baseline_matrix = result.get("baselineMatrix", {})
    for row in baseline_matrix.get("results", []):
        baseline = row["baseline"]
        status = "THIN (<150 trades)" if row["thin"] else "OK"
        if row.get("failure"):
            status += f"; FAILED: {row['failure'].replace('|', '/')}"
        win_rate = "N/A" if baseline["winRatePct"] is None else baseline["winRatePct"]
        expectancy = "N/A" if baseline["expectancyR"] is None else baseline["expectancyR"]
        lines.append(
            f"| {row['strategy']} | {row['variant'] or 'default'} | {row['instrument']} | "
            f"{baseline['trades']} | {win_rate} | {expectancy} | {status} |"
        )
    for failure in baseline_matrix.get("skippedInstruments", []):
        lines.append(
            f"| - | - | {failure['instrument']} | N/A | N/A | N/A | "
            f"FAILED: {failure['reason'].replace('|', '/')} |"
        )
    lines.extend(
        [
            "",
            "A baseline is marked THIN when fewer than 150 replayed trades are available. "
            "Baseline variants are each strategy's registered default; the ACS grid below "
            "includes every declared variant.",
            "",
            "## Rejected cells",
        ]
    )
    if result["results"]:
        lines.extend(
            [
                "| Strategy / variant / instrument | Rejection reason | Cell count |",
                "|---|---|---:|",
            ]
        )
        for item in result["results"]:
            rejected: Dict[str, int] = {}
            for cell in item["cells"]:
                reason = cell.get("recommendationStatus", "No status")
                if reason != "PLATEAU CANDIDATE":
                    rejected[reason] = rejected.get(reason, 0) + 1
            for reason, count in sorted(rejected.items()):
                lines.append(
                    f"| {item['strategy']} / {item['variant'] or 'default'} / "
                    f"{item['instrument']} | {reason} | {count} |"
                )
        lines.append("Individual factor values and reasons are listed in the JSON cell tables.")
    else:
        lines.append("No ACS grid cells were tested.")
    lines.extend(["", "## Results", ""])
    if result["results"]:
        lines.extend(
            [
                "| Strategy | Variant | Instrument | Signals | Recommendation |",
                "|---|---|---|---:|---|",
            ]
        )
        for item in result["results"]:
            rec = item["recommendation"]
            shown = (
                f"stop {rec['stopFactor']} ACS / target {rec['targetFactor']} ACS"
                if rec
                else "No factor survived the check period."
            )
            lines.append(
                f"| {item['strategy']} | {item['variant'] or 'default'} | "
                f"{item['instrument']} | {item['signalCount']} | {shown} |"
            )
        lines.extend(
            [
                "",
                "Every grid cell, condition slice, confidence interval, and rejected-cell reason is in the JSON report.",
            ]
        )
    else:
        lines.append(
            "No grid results were produced. No instrument values were guessed."
        )
    lines.extend(["", "## Strategy summaries", ""])
    lines.extend(
        f"- {item['summary']}"
        for item in result.get("strategySummaries", [])
    )
    lines.extend(["", "## Top 5 check-period expectancy", ""])
    top_check_cells = result.get("topCheckCells", [])
    if top_check_cells:
        lines.extend(
            [
                "| Strategy | Variant | Instrument | ACS lookback | Stop mode | Stop factor | Target factor | Check trades | Check expectancy R |",
                "|---|---|---|---:|---|---:|---:|---:|---:|",
            ]
        )
        for cell in top_check_cells:
            lines.append(
                f"| {cell['strategy']} | {cell['variant'] or 'default'} | "
                f"{cell['instrument']} | {cell['acsLookbackCandles']} | "
                f"{cell['stopMode']} | {cell['stopFactor']} | {cell['targetFactor']} | "
                f"{cell['checkTrades']} | {cell['checkExpectancyR']} |"
            )
    else:
        lines.append("No cells passed the minimum choose/check sample rules.")
    lines.extend(["", "## Failed or timed-out pairs", ""])
    failures = result.get("failures", [])
    if failures:
        lines.extend(
            [
                "| Strategy | Variant | Instrument | Status | Elapsed seconds | Trades found | Reason |",
                "|---|---|---|---|---:|---:|---|",
            ]
        )
        for failure in failures:
            lines.append(
                f"| {failure['strategy']} | {failure.get('variant') or 'default'} | "
                f"{failure['instrument']} | {failure['status']} | "
                f"{failure.get('elapsedSeconds', 'N/A')} | "
                f"{failure.get('tradesFound', 'N/A')} | "
                f"{failure['reason'].replace('|', '/')} |"
            )
    else:
        lines.append("No pairs failed or timed out.")
    lines.extend(
        [
            "",
            "## Assumptions",
            "",
        ]
    )
    lines.extend(f"- {assumption}" for assumption in result["assumptions"])
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: Optional[Sequence[str]] = None) -> None:
    parser = argparse.ArgumentParser(description="Run the offline ACS multiplier study.")
    parser.add_argument(
        "--all-variants",
        action="store_true",
        help="Include every declared strategy variant instead of only defaults.",
    )
    arguments = parser.parse_args(argv)
    result = run_incremental_study(include_all_variants=arguments.all_variants)
    pair_counts = result["pairCounts"]
    print(
        f"{pair_counts['completed']} pairs completed, "
        f"{pair_counts['timedOut']} timed out, {pair_counts['failed']} failed; "
        f"reports written to {JSON_REPORT_PATH.name} and {MARKDOWN_REPORT_PATH.name}."
    )


if __name__ == "__main__":
    main()
