"""Replay three targeted 2GS experiments without changing strategy defaults."""

import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from functools import partial
from math import floor
from pathlib import Path

import numpy as np
from fastapi.encoders import jsonable_encoder

from analysis.two_gs_exit_study import (
    CHECK_START,
    ROOT,
    VolatilityStopReplay,
    candles_for_run,
    higher_transaction_costs,
    saved_run,
    simulation_config,
    volatility_at_close,
)
from analysis.two_gs_profit_protection_study import write_report
from analytics.backtest_analysis import _volatility_regime, analyse_exit_review, summarize_exit_review
from data.bar_store import load_m1
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from engine.simulator import BacktestSimulator
from knowledge.operational_definitions import average_candle_sizes_by_active_days
from research.ai_research import StudyReplay, _period_results, _prepare_strategy


EXPERIMENTS = {
    "two_gs_pre_market_orb": "NAS100",
    "two_gs_asia_fade": "US30",
    "two_gs_first_five_fade": "XAUUSD",
}
RUNNER_PARTIAL = "asia_boundary_partial"
RUNNER_PERCENT = 20
RUNNER_EXTENSION_R = 0.5


class AsiaBoundaryReplay(BacktestSimulator):
    """Keep an EQ partial when it is before the opposite Asia boundary."""

    def __init__(self, *args, leave_runner=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.leave_runner = leave_runner

    def _open_position(self, signal, atr, signal_time, entry_bar):
        if signal.tp_mode != "structural" or not signal.target_candidates:
            raise ValueError("The Asia experiment requires original structural target levels.")

        boundary = signal.target_candidates[-1]
        side = 1 if signal.direction == Direction.BUY else -1
        candidates = [level for level in signal.target_candidates[:-1] if side * (level - boundary) < 0]
        constrained_signal = replace(signal, structural_target_price=boundary, target_candidates=[*candidates, boundary])
        trade = super()._open_position(constrained_signal, atr, signal_time, entry_bar)
        if trade is None or not self.leave_runner or trade.tp_price != boundary:
            return trade

        step, minimum = self.config.lot_step, self.config.minimum_lots
        remaining = trade.size_lots
        # Project the executable EQ partial using the simulator's lot-step rules.
        for _, percent, _ in trade.partial_targets:
            lots = round(floor(trade.size_lots * percent / 100 / step + 1e-12) * step, 8)
            if lots >= minimum and round(remaining - lots, 8) >= minimum:
                remaining = round(remaining - lots, 8)
        runner_lots = round(floor(trade.size_lots * RUNNER_PERCENT / 100 / step + 1e-12) * step, 8)
        boundary_lots = round(remaining - runner_lots, 8)
        if runner_lots < minimum or boundary_lots < minimum:
            return trade

        boundary_percent = 100 * boundary_lots / trade.size_lots
        trade.partial_targets.append((boundary, boundary_percent, RUNNER_PARTIAL))
        trade.tp_price = boundary + side * RUNNER_EXTENSION_R * abs(trade.entry_price - trade.sl_price)
        trade.target_prices.append(trade.tp_price)
        trade.target_distance = abs(trade.tp_price - trade.entry_price)
        return trade


class DirectionalReclaimReplay(StudyReplay):
    """Require the close-back-inside candle's body to point into the range."""

    def __init__(self, strategy, candles, timeframe):
        super().__init__(strategy, {})
        closes = candles["time"] + TIMEFRAME_LENGTHS[timeframe]
        self.body_direction = dict(zip(closes, np.sign(candles["close"] - candles["open"])))

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None:
            return None
        side = 1 if signal.direction == Direction.BUY else -1
        return signal if self.body_direction.get(context.current_time) == side else None


def volatility_at_signals(candles, timeframe, signal_times):
    closes = candles["time"] + TIMEFRAME_LENGTHS[timeframe]
    candle_ranges = candles["high"] - candles["low"]
    averages = candle_ranges.rolling(20, min_periods=1).mean().to_numpy()
    return {
        close: _volatility_regime(averages, index)
        for index, close in enumerate(closes) if close in signal_times
    }


def daily_candle_ranges(candles, timeframe, days):
    closes = candles["time"] + TIMEFRAME_LENGTHS[timeframe]
    return dict(zip(closes, average_candle_sizes_by_active_days(candles, days)))


class RiskTarget:
    """Choose the final target from the actual fill and resolved initial stop."""

    def __init__(self, *args, volatility=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.volatility = volatility or {}
        self.target_multiples = Counter()

    def _open_position(self, signal, atr, signal_time, entry_bar):
        trade = super()._open_position(signal, atr, signal_time, entry_bar)
        if trade is None:
            return None
        side = 1 if trade.direction == Direction.BUY else -1
        regime = self.volatility.get(signal_time)
        multiple = {"High": 2, "Extreme": 3}.get(regime, 1)
        distance = multiple * abs(trade.entry_price - trade.sl_price)
        target = trade.entry_price + side * distance
        # A partial only remains executable when its level precedes the new final exit.
        trade.partial_targets = [item for item in trade.partial_targets if side * (target - item[0]) > 0]
        trade.target_prices = [item[0] for item in trade.partial_targets] + [target]
        trade.tp_price = target
        trade.target_distance = distance
        trade.tp_mode = "risk_multiple"
        self.target_multiples[multiple] += 1
        return trade


class RiskTargetReplay(RiskTarget, BacktestSimulator):
    pass


class AsiaRiskTargetReplay(RiskTarget, AsiaBoundaryReplay):
    pass


def target_variants(strategy, source_strategy, candles, timeframe, simulator):
    signals = getattr(source_strategy, "signals", None)
    if signals is None:
        signals = source_strategy.replay.signals
    volatility = volatility_at_signals(candles, timeframe, signals)
    return [
        ("Fixed 1R target", strategy, simulator, {}),
        ("Volatility target 1R / 2R / 3R", strategy, simulator, {"volatility": volatility}),
    ]


def review_trades(result, minute_candles, config, timeframe):
    trades = [{
        "id": trade.id, "pair": trade.symbol, "direction": trade.direction.value,
        "entryPrice": trade.entry_price, "stopLoss": trade.sl_price, "takeProfit": trade.tp_price,
        "openedAt": trade.entry_time.isoformat(), "closedAt": trade.exit_time.isoformat(),
        "exitReason": trade.exit_reason,
    } for trade in result.trades]
    half_spread = config.spread_pips * config.pip_size / 2
    candle_seconds = int(TIMEFRAME_LENGTHS[timeframe].total_seconds())
    return {
        str(window): summarize_exit_review(analyse_exit_review(
            trades, minute_candles, half_spread, candle_seconds, window,
        ))
        for window in (60, 120)
    }


def run_case(row, *, volatility_study=False):
    name, symbol = row["strategy"], row["pair"]
    saved = saved_run(row["resultId"])
    source = saved["config"]
    timeframe = source["timeframe"]
    candles = candles_for_run(saved, symbol)
    minute_candles = load_m1(symbol)[["time", "open", "high", "low"]]
    base_config = simulation_config(saved, symbol)
    original = _prepare_strategy(candles, source, symbol, {})
    variants = [("Original management", StudyReplay(original, {}), BacktestSimulator, {})]
    if name == "two_gs_pre_market_orb":
        sizes = volatility_at_close(candles, timeframe)["trailing_7_days_m5"].to_dict()
        weekly = VolatilityStopReplay(original, sizes, 3)
        variants.append(("3× trailing 7-day M5 candle range stop", weekly, BacktestSimulator, {}))
        if volatility_study:
            for label, days in (("today", 1), ("today + previous trading date", 2)):
                daily = daily_candle_ranges(candles, timeframe, days)
                for multiple in (1, 3):
                    variants.append((
                        f"{multiple}× {label} M5 candle range stop",
                        VolatilityStopReplay(original, daily, multiple), BacktestSimulator, {},
                    ))
            variants.extend(target_variants(weekly, original, candles, timeframe, RiskTargetReplay))
    elif name == "two_gs_asia_fade":
        variants.extend((
            ("Asia boundary final target", StudyReplay(original, {}), AsiaBoundaryReplay, {}),
            ("Asia boundary plus 20% runner at +0.5R", StudyReplay(original, {}), AsiaBoundaryReplay, {"leave_runner": True}),
        ))
        if volatility_study:
            variants.extend(target_variants(StudyReplay(original, {}), original, candles, timeframe, AsiaRiskTargetReplay))
    elif name == "two_gs_first_five_fade":
        close_back = _prepare_strategy(candles, {**source, "variant": "close_back_inside"}, symbol, {})
        directional_reclaim = DirectionalReclaimReplay(close_back, candles, timeframe)
        if not volatility_study:
            variants.append(("Close back inside", StudyReplay(close_back, {}), BacktestSimulator, {}))
        variants.append(("Close back inside with directional body", directional_reclaim, BacktestSimulator, {}))
        if volatility_study:
            variants.extend(target_variants(directional_reclaim, close_back, candles, timeframe, RiskTargetReplay))

    results = []
    for cost_label, config in (("saved", base_config), ("50% higher", higher_transaction_costs(base_config))):
        for label, strategy, simulator_type, options in variants:
            simulator = simulator_type(
                candles, strategy, source["startingBalance"], min(source["riskPerTradePercent"], 1.0),
                symbol=symbol, config=config, **options,
            )
            result = simulator.run()
            if label == "Original management" and cost_label == "saved":
                summary = saved["overview"]
                if (result.total_trades != summary["totalTrades"]
                        or abs(result.return_percent - summary["netReturnPercent"]) > 0.02):
                    raise ValueError(f"{name} {symbol} original replay differs from its saved run.")
            periods = _period_results(result, CHECK_START)
            results.append({
                "variant": label, "costs": cost_label,
                "full": {
                    "trades": result.total_trades, "winRate": result.win_rate,
                    "netReturnPercent": result.return_percent, "maxDrawdownPercent": result.max_drawdown_percent,
                    "expectancyR": result.expectancy_r, "profitFactor": result.profit_factor,
                },
                **periods,
                "exitReview": review_trades(result, minute_candles, config, timeframe),
                "runnerPartialsFilled": sum(
                    any(fill.reason == RUNNER_PARTIAL for fill in trade.exit_fills) for trade in result.trades
                ),
                **({"targetMultiples": dict(simulator.target_multiples)} if isinstance(simulator, RiskTarget) else {}),
            })
            print(f"{symbol} {name}: {label}, {cost_label} costs", flush=True)
            del result, simulator
    quality = saved["dataQuality"]
    return {
        "strategy": name, "pair": symbol, "sourceResultId": row["resultId"], "timeframe": timeframe,
        "firstCandle": quality["firstTime"], "lastCandle": quality["lastTime"], "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--volatility-study", action="store_true")
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    rows = [row for row in matrix["results"] if EXPERIMENTS.get(row["strategy"]) == row["pair"]]
    if len(rows) != len(EXPERIMENTS) or set(row["strategy"] for row in rows) != set(EXPERIMENTS):
        raise ValueError("The source matrix must contain the three saved experiment baselines.")
    with ProcessPoolExecutor(max_workers=len(EXPERIMENTS)) as pool:
        results = list(pool.map(partial(run_case, volatility_study=args.volatility_study), rows))
    report = {
        "label": "Prototype - unverified", "matrixId": matrix["jobId"], "checkStart": CHECK_START.isoformat(),
        "method": (
            "Chronological M5 replays on the original pair-specific history. Validate original trade count and "
            "return against the source matrix. Compare saved costs and a simultaneous 50% increase in spread, "
            "commission and slippage. The 2026 check has been used in earlier studies. Recompute position size "
            "using the existing risk rules in each replay."
        ),
        "implementation": {
            "orb": "Change initial stop only. Use three times the mean high-low range of completed M5 candles over the trailing seven days.",
            "asia": (
                "Treat the opposite Asia boundary as the final target. Retain EQ as a partial when it is closer "
                "than the boundary and ahead of entry. The runner version leaves up to 20% of original size for "
                "a target 0.5 initial stop distances beyond the boundary, subject to the broker's volume step "
                "and minimum. Cases too small to split follow the boundary-only plan. Existing R fallback remains "
                "available when structural targets are behind the fill."
            ),
            "gold": "Compare the touch entry with a close back inside the opening range, then require the same reclaim candle to have a body in the trade direction.",
        },
        "results": results,
    }
    if args.volatility_study:
        report["implementation"]["volatilityTargets"] = (
            "Compare a fixed 1R final target with 1R in Low, Normal or Unknown volatility, 2R in High, "
            "and 3R in Extreme. Use the existing volatility rank of the latest 20-candle mean range against "
            "the last 500 candles, evaluated at the closed signal candle. R is the fill-to-stop distance. "
            "The ORB target comparison uses the weekly 3× stop, Asia uses its boundary setup with EQ partials "
            "before the selected target, and Gold uses directional reclaim. Existing trailing stops and "
            "close exits still apply."
        )
        report["implementation"]["dailyStops"] = (
            "On NAS100 ORB, compare multipliers of 1 and 3 on completed M5 high-low ranges for the signal "
            "candle's UTC date and for that date pooled with the previous UTC date with candles. The "
            "current date contributes only closed candles through the signal. Target and trailing logic "
            "follow the original ORB for each stop-only replay."
        )
    write_report(args.output, jsonable_encoder(report, custom_encoder={np.generic: lambda value: value.item()}))
    with args.output.with_suffix(".csv").open("w", encoding="utf-8-sig", newline="") as stream:
        columns = [
            "strategy", "pair", "variant", "costs", "period", "trades", "netReturnPercent",
            "maxDrawdownPercent", "expectancyR", "profitFactor", "winRate", "runnerPartialsFilled",
            "target1RTrades", "target2RTrades", "target3RTrades",
        ]
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for case in results:
            for result in case["results"]:
                for period in ("full", "train", "check"):
                    writer.writerow({
                        "strategy": case["strategy"], "pair": case["pair"], "variant": result["variant"],
                        "costs": result["costs"], "period": period,
                        "runnerPartialsFilled": result["runnerPartialsFilled"] if period == "full" else "",
                        **({
                            f"target{multiple}RTrades": result["targetMultiples"].get(multiple, 0)
                            for multiple in (1, 2, 3)
                        } if "targetMultiples" in result and period == "full" else {}),
                        **{key: result[period][key] for key in columns if key in result[period]},
                    })


if __name__ == "__main__":
    main()
