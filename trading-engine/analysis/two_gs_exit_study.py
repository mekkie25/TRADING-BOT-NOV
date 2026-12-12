"""Compare plain M5 exit brackets on recorded 2GS signals using the simulator."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import replace
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path

import numpy as np
import pandas as pd

from analysis.acs_multiplier_study import _conversion_lookup
from broker.costs import default_spread_pips
from data import bar_store
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction, Signal
from engine.parallel_signals import PrecomputedSignals
from engine.simulator import BacktestConfig, BacktestSimulator
from strategies.registry import build_strategy


ROOT = Path(__file__).resolve().parents[1]
CHECK_START = datetime(2026, 1, 1, tzinfo=timezone.utc)
BRACKETS = ((1.5, 3.0), (2.5, 2.5), (3.0, 6.0))
MIN_TRADES = 30
BASES = ("fixed", "last_20_m5", "trailing_7_days_m5")
ENTRY_ALTERNATIVES = {
    "two_gs_grabber": ("continuation", {}),
    "the_rubber_band": ("2gs_v1_1", {"rb_allow_trend_day": True}),
}
STOP_ONLY_PAIRS = {
    ("two_gs_asia_fade", "NAS100"),
    ("two_gs_asia_fade", "US30"),
    ("two_gs_first_five_fade", "XAUUSD"),
    ("two_gs_grids", "XAUUSD"),
    ("two_gs_pre_market_orb", "DAX"),
    ("two_gs_pre_market_orb", "NAS100"),
}


def saved_run(result_id):
    path = ROOT / "data" / "saved_backtests" / f"{result_id}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def candles_for_run(saved, symbol):
    quality = saved["dataQuality"]
    first, last = (pd.Timestamp(quality[key]) for key in ("firstTime", "lastTime"))
    timeframe = saved["config"]["timeframe"]
    candles = bar_store.load_candles(symbol, timeframe)
    candles = candles.loc[candles["time"].between(first, last)].reset_index(drop=True)
    if len(candles) != quality["candleCount"] or candles["time"].iat[0] != first or candles["time"].iat[-1] != last:
        raise ValueError(f"Stored {timeframe} candles do not match the saved run's dates and candle count. Run a fresh backtest first.")
    return candles


def recorded_signals(saved):
    """Include signals blocked by an earlier position or by the original exit sizing."""
    signals = {}
    for row in [*saved["trades"], *saved["skippedSignals"]]:
        if not row.get("signalTime") or row.get("reason") == "spread_above_strategy_limit":
            continue
        stamp = datetime.fromisoformat(row["signalTime"])
        direction = Direction(row["direction"].upper())
        if stamp in signals and signals[stamp] != direction:
            raise ValueError(f"Conflicting recorded directions at {stamp}.")
        signals[stamp] = direction
    return signals


def volatility_at_close(candles, timeframe="M5"):
    close_times = candles["time"] + TIMEFRAME_LENGTHS[timeframe]
    ranges = pd.Series((candles["high"] - candles["low"]).to_numpy(), index=close_times)
    week = pd.Timedelta(days=7)
    return {
        "last_20_m5": ranges.rolling(20, min_periods=20).mean(),
        "trailing_7_days_m5": ranges.rolling(week, min_periods=20).mean().where(ranges.index >= ranges.index[0] + week),
    }


def simulation_config(saved, symbol):
    source = saved["config"]
    spec, costs = source["executionSpec"], source["costs"]
    conversion = source.get("currencyConversion")
    return BacktestConfig(
        pip_size=spec["pipSize"], pip_value_per_lot=spec["pipValuePerLot"],
        spread_pips=costs["spreadPips"], slippage_pips=costs["slippagePips"],
        commission_per_lot_per_side=costs["commissionPerLot"],
        minimum_lots=spec["minimumLots"], lot_step=spec["lotStep"], maximum_lots=spec["maximumLots"],
        normal_spread_pips=default_spread_pips(symbol, spec["pipSize"]),
        exit_mode=source.get("exitMode", "strategy"), apply_live_risk_rules=source["applyLiveRiskRules"],
        quote_currency=source["quoteCurrency"],
        quote_to_usd_rate_at=_conversion_lookup(symbol, conversion_spec=conversion) if conversion else None,
        conversion_symbol=conversion["symbol"] if conversion else None,
        conversion_operation=conversion["operation"] if conversion else None,
        conversion_rate_timing=conversion["rateTiming"] if conversion else None,
        **source.get("replayRiskLimits", {}),
    )


def trial_replay(candles, signals, distances, bracket, saved, symbol, config, allow_entry):
    stop, target = bracket
    replay = PrecomputedSignals(saved["config"]["strategyId"], "M5", [symbol])
    if allow_entry is not None:
        replay.allow_entry = allow_entry
    replay.signals = {
        stamp: Signal(
            direction=direction, sl_mode="volatility_scaled", tp_mode="volatility_scaled",
            stop_distance=distance * stop, target_distance=distance * target,
        )
        for stamp, direction in signals.items()
        if isfinite(distance := distances.get(stamp, float("nan"))) and distance > 0
    }
    source = saved["config"]
    return BacktestSimulator(
        candles, replay, source["startingBalance"], min(source["riskPerTradePercent"], 1.0),
        symbol=symbol, config=config,
    ).run()


def higher_transaction_costs(config):
    return replace(
        config, spread_pips=config.spread_pips * 1.5, slippage_pips=config.slippage_pips * 1.5,
        commission_per_lot_per_side=config.commission_per_lot_per_side * 1.5,
    )


def metrics(trades, equity):
    """Use period-opening equity and reset the drawdown peak at the boundary."""
    marked = np.asarray(equity, dtype=float)
    peak = np.maximum.accumulate(marked)
    pnl = [cash for cash, _ in trades]
    loss = -sum(value for value in pnl if value < 0)
    return {
        "trades": len(trades),
        "expectancyR": float(np.mean([r for _, r in trades])) if trades else None,
        "netReturnPercent": float((marked[-1] / marked[0] - 1) * 100),
        "maxDrawdownPercent": float(np.max((peak - marked) / peak) * 100),
        "profitFactor": sum(value for value in pnl if value > 0) / loss if loss else None,
    }


def summarize_period(equity, trades, check, check_start=CHECK_START):
    dates, values = zip(*equity)
    split = int(np.searchsorted(np.asarray(dates), check_start, side="right"))
    # Include the final mark at or before the boundary in each period.
    period_equity = values[max(0, split - 1):] if check else values[:split]
    period_trades = [
        (pnl, r) for opened, closed, pnl, r in trades
        if (opened >= check_start if check else opened < check_start and closed <= check_start)
    ]
    return metrics(period_trades, period_equity)


def quarterly_returns(equity):
    marks = pd.Series([point for _, point in equity], index=pd.DatetimeIndex([stamp for stamp, _ in equity]))
    starting_mark = marks.loc[:CHECK_START].iat[-1]
    quarters = marks.loc[marks.index > CHECK_START].resample("QE").last()
    equity_at_start = quarters.shift(1, fill_value=starting_mark)
    return {stamp.strftime("%Y-%m"): value for stamp, value in ((quarters / equity_at_start - 1) * 100).items()}


def stress_bracket(row):
    symbol, selected = row["pair"], row["selected"]
    saved = saved_run(row["resultId"])
    candles = candles_for_run(saved, symbol)
    signals = recorded_signals(saved)
    basis = selected["basis"]
    distances = (
        dict.fromkeys(signals, row["fixedPriceUnit"]) if basis == "fixed"
        else volatility_at_close(candles)[basis].reindex(list(signals)).to_dict()
    )
    source_strategy = build_strategy(row["strategy"], "M5", saved["config"]["variant"], symbol)
    allow_entry = getattr(source_strategy, "allow_entry", None)
    config = simulation_config(saved, symbol)
    bracket = (selected["stop"], selected["target"])
    report = {"strategy": row["strategy"], "pair": symbol, "status": "completed"}
    baseline_equity = [(datetime.fromisoformat(p["date"]), p["equity"]) for p in saved["overview"]["equityCurve"]]
    report["baselineQuarterlyReturnPercent"] = quarterly_returns(baseline_equity)
    for label, costs in (("reference", config), ("higherCosts", higher_transaction_costs(config))):
        trial = trial_replay(candles, signals, distances, bracket, saved, symbol, costs, allow_entry)
        equity = [(point["time"], point["equity"]) for point in trial.equity_curve]
        check = summarize_period(equity, [(t.entry_time, t.exit_time, t.pnl, t.r_multiple) for t in trial.trades], True)
        if label == "reference" and abs(check["netReturnPercent"] - selected["check"]["netReturnPercent"]) > 1e-8:
            raise ValueError("The selected bracket did not reproduce its recorded 2026 return.")
        report[label] = {"check": check, "quarterlyReturnPercent": quarterly_returns(equity)}
        del trial
    return report


def simulate_entry_alternative(row):
    symbol = row["pair"]
    saved = saved_run(row["resultId"])
    candles = candles_for_run(saved, symbol)
    variant, parameters = ENTRY_ALTERNATIVES[row["strategy"]]
    strategy = build_strategy(row["strategy"], "M5", variant, symbol)
    strategy.parameters = dict(parameters)
    strategy.prepare(candles)
    source = saved["config"]
    replay = BacktestSimulator(
        candles, strategy, source["startingBalance"], min(source["riskPerTradePercent"], 1.0),
        symbol=symbol, config=simulation_config(saved, symbol),
    ).run()
    equity = [(point["time"], point["equity"]) for point in replay.equity_curve]
    trades = [(t.entry_time, t.exit_time, t.pnl, t.r_multiple) for t in replay.trades]
    return {
        "strategy": row["strategy"], "pair": symbol, "variant": variant, "parameters": parameters,
        "status": "completed", "train": summarize_period(equity, trades, False),
        "check": summarize_period(equity, trades, True),
    }


class VolatilityStopReplay:
    """Replace only the initial stop distance and forward the strategy's exit hooks."""

    def __init__(self, strategy, sizes, multiple):
        self.strategy = strategy
        self.sizes = sizes
        self.multiple = multiple

    def __getattr__(self, name):
        return getattr(self.strategy, name)

    def on_bar(self, context):
        signal = self.strategy.on_bar(context)
        if signal is None:
            return None
        size = self.sizes.get(context.current_time, float("nan"))
        if not isfinite(size) or size <= 0:
            return None
        return replace(signal, sl_mode="volatility_scaled", stop_distance=self.multiple * size)


def simulate_managed_stop_alternative(row):
    symbol = row["pair"]
    saved = saved_run(row["resultId"])
    candles = candles_for_run(saved, symbol)
    training_candles = candles.loc[candles["time"] < CHECK_START]
    source = saved["config"]
    strategy = build_strategy(row["strategy"], "M5", source["variant"], symbol)
    strategy.parameters = dict(source["parameters"])
    strategy.prepare(candles)
    sizes = {basis: series.to_dict() for basis, series in volatility_at_close(candles).items()}
    config = simulation_config(saved, symbol)

    def simulate(frame, trial_strategy, trial_config=config):
        return BacktestSimulator(
            frame, trial_strategy, source["startingBalance"], min(source["riskPerTradePercent"], 1.0),
            symbol=symbol, config=trial_config,
        ).run()

    def check_metrics(trial):
        return summarize_period(
            [(point["time"], point["equity"]) for point in trial.equity_curve],
            [(t.entry_time, t.exit_time, t.pnl, t.r_multiple) for t in trial.trades], True,
        )

    original = simulate(candles, strategy)
    if original.total_trades != saved["overview"]["totalTrades"] or abs(original.return_percent - saved["overview"]["netReturnPercent"]) > 0.02:
        raise ValueError("The regenerated baseline does not match the saved trade count and return.")
    baseline = check_metrics(original)
    del original
    candidates = []
    for basis in sizes:
        for stop in (2.0, 3.0):
            trial_strategy = VolatilityStopReplay(strategy, sizes[basis], stop)
            trial = simulate(training_candles, trial_strategy)
            train = metrics([(t.pnl, t.r_multiple) for t in trial.trades], [point["equity"] for point in trial.equity_curve])
            candidates.append({"basis": basis, "stop": stop, "train": train})
            del trial
    report = {"strategy": row["strategy"], "pair": symbol, "baselineCheck": baseline, "trainingCandidates": candidates}
    eligible = [candidate for candidate in candidates if candidate["train"]["trades"] >= MIN_TRADES]
    if not eligible:
        return {**report, "status": "too few executed training trades"}
    winner = max(eligible, key=lambda candidate: candidate["train"]["netReturnPercent"])
    selected = VolatilityStopReplay(strategy, sizes[winner["basis"]], winner["stop"])
    check = check_metrics(simulate(candles, selected))
    status = compare_candidate(winner["train"], check, baseline)
    result = {**report, "status": status, "selected": {**winner, "check": check}}
    if status == "positive improvement in check":
        result["checkWith50PercentHigherCosts"] = check_metrics(simulate(candles, selected, higher_transaction_costs(config)))
    return result


def compare_candidate(train, check, baseline):
    if check["trades"] < MIN_TRADES:
        return "too few check trades"
    if train["netReturnPercent"] <= 0 or train["expectancyR"] <= 0:
        return "no positive training candidate"
    if check["expectancyR"] <= 0 or check["netReturnPercent"] <= 0:
        return "negative check result"
    if check["netReturnPercent"] <= baseline["netReturnPercent"]:
        return "baseline did better in check"
    return "positive improvement in check"


def evaluate_pair(row):
    symbol = row["pair"]
    saved = saved_run(row["resultId"])
    signals = recorded_signals(saved)
    equity = [(datetime.fromisoformat(point["date"]), point["equity"]) for point in saved["overview"]["equityCurve"]]
    trades = [
        (datetime.fromisoformat(trade["openedAt"]), datetime.fromisoformat(trade["closedAt"]), trade["pnl"], trade["rMultiple"])
        for trade in saved["trades"]
    ]
    baseline = {"train": summarize_period(equity, trades, False), "check": summarize_period(equity, trades, True)}
    del equity, trades
    report = {"strategy": row["strategy"], "pair": symbol, "resultId": row["resultId"],
              "signalCount": len(signals), "baseline": baseline,
              "firstTime": saved["dataQuality"]["firstTime"], "lastTime": saved["dataQuality"]["lastTime"]}
    train_signals = {stamp: side for stamp, side in signals.items() if stamp < CHECK_START}
    if len(train_signals) < MIN_TRADES:
        return {**report, "status": "no recorded signals" if not signals else "too few training signals"}

    candles = candles_for_run(saved, symbol)
    training_candles = candles.loc[candles["time"] < CHECK_START]
    volatility = volatility_at_close(candles)
    fixed = float(volatility["last_20_m5"].reindex(list(train_signals)).median())
    distances = {name: series.reindex(list(signals)).to_dict() for name, series in volatility.items()}
    distances["fixed"] = dict.fromkeys(signals, fixed)
    config = simulation_config(saved, symbol)
    source_strategy = build_strategy(row["strategy"], "M5", saved["config"]["variant"], symbol)
    allow_entry = getattr(source_strategy, "allow_entry", None)
    candidates = []
    for basis in BASES:
        for bracket in BRACKETS:
            trial = trial_replay(training_candles, train_signals, distances[basis], bracket, saved, symbol, config, allow_entry)
            summary = metrics([(t.pnl, t.r_multiple) for t in trial.trades], [point["equity"] for point in trial.equity_curve])
            candidates.append({"basis": basis, "stop": bracket[0], "target": bracket[1], "train": summary})
            del trial
    report["fixedPriceUnit"] = fixed
    report["trainingCandidates"] = candidates
    eligible = [candidate for candidate in candidates if candidate["train"]["trades"] >= MIN_TRADES]
    if not eligible:
        return {**report, "status": "too few executed training trades"}
    winner = max(eligible, key=lambda candidate: candidate["train"]["netReturnPercent"])
    trial = trial_replay(candles, signals, distances[winner["basis"]], (winner["stop"], winner["target"]),
                         saved, symbol, config, allow_entry)
    check = summarize_period(
        [(point["time"], point["equity"]) for point in trial.equity_curve],
        [(t.entry_time, t.exit_time, t.pnl, t.r_multiple) for t in trial.trades], True,
    )
    status = compare_candidate(winner["train"], check, baseline["check"])
    return {**report, "status": status, "selected": {**winner, "check": check}}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--entry-alternatives", action="store_true")
    modes.add_argument("--managed-stops", action="store_true")
    modes.add_argument("--stress-study", type=Path)
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    report = {
        "label": "Prototype - unverified", "matrixId": matrix["jobId"], "checkStart": CHECK_START.isoformat(),
        "status": "running", "minimumTradesPerPeriod": MIN_TRADES,
        "method": (
            "Reuse saved signals and skipped signals. Replace strategy exits with a single stop and target. "
            "Compare fixed price distances calibrated on the training median M5 ACS, rolling 20 completed M5 candles, "
            "and rolling seven calendar days of completed M5 candles. Pick one bracket per pair on pre-2026 net return. "
            "Replay the selected bracket over all candles and score the 2026 period without retuning."
        ),
        "results": [],
    }
    rows = matrix["results"]
    evaluate = evaluate_pair
    if args.entry_alternatives:
        rows = [row for row in rows if row["strategy"] in ENTRY_ALTERNATIVES]
        evaluate = simulate_entry_alternative
        report["method"] = "Test two existing entry alternatives with their strategy exits on the same chronological split."
    elif args.managed_stops:
        rows = [row for row in rows if (row["strategy"], row["pair"]) in STOP_ONLY_PAIRS]
        evaluate = simulate_managed_stop_alternative
        report["method"] = (
            "Repeat selected high-signal pairs with 2x/3x initial stop distances and the original management hooks. "
            "Risk-multiple targets and other rules dependent on the stop follow the changed stop. "
            "Select on pre-2026 data and stress passing checks at 50% higher transaction costs."
        )
    elif args.stress_study:
        study = json.loads(args.stress_study.read_text(encoding="utf-8"))
        if study["status"] != "completed" or study["matrixId"] != matrix["jobId"]:
            parser.error("The stress study requires a completed exit study from this matrix.")
        rows = [row for row in study["results"] if row["status"] == "positive improvement in check"]
        evaluate = stress_bracket
        report["method"] = "Recheck the passing brackets at original and 50% higher costs and report 2026 quarterly results."
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(evaluate, row): row for row in rows}
        for count, future in enumerate(as_completed(futures), start=1):
            row = futures[future]
            try:
                result = future.result()
            except Exception as error:
                result = {"strategy": row["strategy"], "pair": row["pair"], "status": "error", "error": str(error)}
            report["results"].append(result)
            print(f"{count}/{len(futures)} {row['strategy']} {row['pair']}: {result['status']}", flush=True)
            args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    order = {(row["strategy"], row["pair"]): index for index, row in enumerate(matrix["results"])}
    report["results"].sort(key=lambda result: order[(result["strategy"], result["pair"])])
    report["status"] = "completed"
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
