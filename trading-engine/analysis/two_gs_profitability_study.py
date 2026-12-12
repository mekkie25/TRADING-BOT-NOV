"""Check original 2GS exits with entry filters, existing variants, and higher costs."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from analysis.two_gs_exit_study import (
    CHECK_START,
    candles_for_run,
    higher_transaction_costs,
    quarterly_returns,
    saved_run,
    simulation_config,
    summarize_period,
)
from data.timeframes import TIMEFRAME_LENGTHS
from engine.simulator import BacktestSimulator
from research.ai_research import MARKET_ZONE, WEEKDAYS, StudyReplay, _period_results, _prepare_strategy


TRAIN_DIVISION = datetime(2025, 1, 1, tzinfo=timezone.utc)
MIN_TRAIN_TRADES = 40
MIN_CHECK_TRADES = 30
ALTERNATIVES = {
    "two_gs_grabber": [("reverse_kick", {}), ("a_tier", {})],
    "two_gs_asia_fade": [("second_candle_confirmation", {})],
    "two_gs_asia_breakout": [("retest", {}), ("oi_oi", {})],
    "two_gs_power_ranger": [("two_candle_confirmation", {})],
    "two_gs_first_five_fade": [("close_back_inside", {})],
    "two_gs_grids": [("five_dollars_each_way", {})],
    "two_gs_513": [(None, {"scale_in_entries": 1}), (None, {"scale_in_entries": 1, "sl_mode": "fixed"})],
    "the_flip": [(None, {"cross_hold_min": 15}), (None, {"cross_hold_min": 30})],
    "two_gs_pre_market_orb": [("pre_market_15m", {})],
    "two_gs_pivot_retest": [("weekly_pivot_bounce", {})],
    "two_gs_first_pullback": [("daily_flip_hold", {})],
}


def choose_filter(trades):
    """Screen only fully closed training trades and pick at most one restriction."""
    years = [[], []]
    for trade in trades:
        entry = datetime.fromisoformat(trade["openedAt"])
        exit_time = datetime.fromisoformat(trade["closedAt"])
        if exit_time >= CHECK_START or entry < TRAIN_DIVISION < exit_time:
            continue
        years[int(entry >= TRAIN_DIVISION)].append((entry.astimezone(MARKET_ZONE).weekday(), trade["direction"], trade["rMultiple"]))

    candidates = []
    for key, excluded in [("weekday", day) for day in range(5)] + [("direction", side) for side in ("BUY", "SELL")]:
        column = 0 if key == "weekday" else 1
        periods = []
        for year in years:
            kept = [row[2] for row in year if row[column] != excluded]
            removed = [row[2] for row in year if row[column] == excluded]
            periods.append({"kept": len(kept), "removed": len(removed), "keptR": sum(kept), "removedR": sum(removed)})
        kept_count = sum(period["kept"] for period in periods)
        total = kept_count + sum(period["removed"] for period in periods)
        if (kept_count < MIN_TRAIN_TRADES or kept_count < 0.4 * total
                or any(p["kept"] < 15 or p["removed"] < 8 or p["removedR"] >= 0 for p in periods)
                or sum(period["keptR"] for period in periods) <= 0):
            continue
        label = f"Skip {WEEKDAYS[excluded]} entries" if key == "weekday" else ("Short only" if excluded == "BUY" else "Long only")
        candidates.append({"kind": key, "excluded": excluded, "label": label, "trainingScreen": periods})
    return max(candidates, key=lambda row: -sum(p["removedR"] for p in row["trainingScreen"]), default=None)


class FilteredReplay(StudyReplay):
    def __init__(self, original, candidate, entry_days):
        weekday = candidate["kind"] == "weekday"
        super().__init__(original, {}, entry_days=entry_days if weekday else None,
                         skipped_day=candidate["excluded"] if weekday else None)
        self.excluded_side = None if weekday else candidate["excluded"]

    def on_bar(self, context):
        signal = super().on_bar(context)
        return signal if signal is not None and signal.direction.value != self.excluded_side else None


def saved_periods(saved):
    equity = [(datetime.fromisoformat(point["date"]), point["equity"]) for point in saved["overview"]["equityCurve"]]
    trades = [(datetime.fromisoformat(t["openedAt"]), datetime.fromisoformat(t["closedAt"]), t["pnl"], t["rMultiple"])
              for t in saved["trades"]]
    return {"train": summarize_period(equity, trades, False), "check": summarize_period(equity, trades, True)}


def comparison_status(trial, baseline):
    train, check = trial["train"], trial["check"]
    if train["trades"] < MIN_TRAIN_TRADES or check["trades"] < MIN_CHECK_TRADES:
        return "small sample"
    if train["netReturnPercent"] <= 0 or train["expectancyR"] <= 0:
        return "training did not support change"
    if check["netReturnPercent"] <= 0 or check["expectancyR"] <= 0:
        return "check period negative"
    if check["netReturnPercent"] <= baseline["check"]["netReturnPercent"]:
        return "original returned more in check"
    return "improved before cost stress"


def evaluate_pair(row):
    name, symbol = row["strategy"], row["pair"]
    saved = saved_run(row["resultId"])
    source = saved["config"]
    baseline = saved_periods(saved)
    selected_filter = choose_filter(saved["trades"])
    alternatives = ALTERNATIVES.get(name, [])
    if name == "the_flip" and symbol == "XAUUSD" and not saved["trades"]:
        alternatives = []
    original_lead = baseline["check"]["trades"] >= MIN_CHECK_TRADES and baseline["check"]["netReturnPercent"] > 0
    output = {"strategy": name, "pair": symbol, "resultId": row["resultId"], "baseline": baseline,
              "entryFilter": selected_filter, "variantScreen": [], "status": "reviewed"}
    if not (selected_filter or alternatives or original_lead):
        return output

    candles = candles_for_run(saved, symbol)
    config = simulation_config(saved, symbol)
    stressed_config = higher_transaction_costs(config)
    risk_percent = min(source["riskPerTradePercent"], 1.0)

    def run(strategy, costs=config):
        return BacktestSimulator(candles, strategy, source["startingBalance"], risk_percent, symbol=symbol, config=costs).run()

    def finish(trial, strategy, data):
        status = comparison_status(trial, baseline)
        result = {**data, **trial, "status": status}
        if status == "improved before cost stress":
            stressed = run(strategy, stressed_config)
            check = _period_results(stressed, CHECK_START)["check"]
            result["checkWithHigherCosts"] = check
            result["quarterlyWithHigherCosts"] = quarterly_returns([(p["time"], p["equity"]) for p in stressed.equity_curve])
            original_check = stressed_baseline()
            if (check["trades"] >= MIN_CHECK_TRADES and check["netReturnPercent"] > 0 and check["expectancyR"] > 0
                    and check["netReturnPercent"] > original_check["netReturnPercent"]):
                result["status"] = "positive after cost stress"
            else:
                result["status"] = "failed cost stress"
        return result

    original = None

    def original_strategy():
        nonlocal original, baseline
        if original is None:
            original = _prepare_strategy(candles, source, symbol, {})
            replay = run(StudyReplay(original, {}))
            stats = saved["overview"]
            if replay.total_trades != stats["totalTrades"] or abs(replay.return_percent - stats["netReturnPercent"]) > 0.02:
                raise ValueError("The original replay did not match the saved trade count and return.")
            baseline = _period_results(replay, CHECK_START)
            output["baseline"] = baseline
            output["baselineReproduced"] = True
        return original

    def stressed_baseline():
        if "originalCheckWithHigherCosts" not in output:
            replay = run(StudyReplay(original_strategy(), {}), stressed_config)
            output["originalCheckWithHigherCosts"] = _period_results(replay, CHECK_START)["check"]
        return output["originalCheckWithHigherCosts"]

    if selected_filter:
        opens = candles["time"]
        next_days = opens.shift(-1).dt.tz_convert(MARKET_ZONE).dt.weekday
        entry_days = dict(zip(opens + TIMEFRAME_LENGTHS[source["timeframe"]], next_days))
        replay = FilteredReplay(original_strategy(), selected_filter, entry_days)
        trial = _period_results(run(replay), CHECK_START)
        output["entryFilter"] = finish(trial, replay, selected_filter)

    best = None
    for variant, changes in alternatives:
        variant = variant or source["variant"]
        parameters = {**(source.get("parameters") or {}), **changes}
        if variant == source["variant"] and parameters == (source.get("parameters") or {}):
            continue
        variant_source = {**source, "variant": variant, "parameters": parameters}
        strategy = _prepare_strategy(candles, variant_source, symbol, {})
        trial = _period_results(run(StudyReplay(strategy, {})), CHECK_START)
        evidence = {"variant": variant, "changes": changes, "train": trial["train"]}
        output["variantScreen"].append(evidence)
        if trial["train"]["trades"] >= MIN_TRAIN_TRADES and (
            best is None or trial["train"]["netReturnPercent"] > best[0]["train"]["netReturnPercent"]
        ):
            best = (trial, strategy, evidence)
    if best is not None:
        original_strategy()
        trial, strategy, evidence = best
        output["selectedVariant"] = finish(trial, StudyReplay(strategy, {}), evidence)

    if original_lead:
        stressed_baseline()
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    report = {
        "label": "Prototype - unverified", "matrixId": matrix["jobId"], "status": "running",
        "checkStart": CHECK_START.isoformat(), "minTrainTrades": MIN_TRAIN_TRADES, "minCheckTrades": MIN_CHECK_TRADES,
        "method": (
            "Screen each pair for one weekday or direction exclusion using recorded trades from two periods before 2026. "
            "Recompute the original backtest and reapply one-position gating with the new entry filter. "
            "Compare a predeclared set of existing variants using training returns. Score the chosen settings on 2026 candles "
            "and rerun positive improvements and their original baselines with 50% higher spread, commission, and slippage."
        ),
        "results": [],
    }
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(evaluate_pair, row): row for row in matrix["results"]}
        for index, future in enumerate(as_completed(futures), 1):
            source = futures[future]
            try:
                result = future.result()
            except Exception as error:
                result = {"strategy": source["strategy"], "pair": source["pair"], "status": "error",
                          "error": f"{type(error).__name__}: {error}"}
            report["results"].append(result)
            studies = [result[key].get("status", "candidate screened") for key in ("entryFilter", "selectedVariant") if result.get(key)]
            note = ", ".join(studies) or result.get("error") or result["status"]
            print(f"{index}/{len(futures)} {source['strategy']} {source['pair']}: {note}", flush=True)
            args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    order = {(r["strategy"], r["pair"]): i for i, r in enumerate(matrix["results"])}
    report["results"].sort(key=lambda row: order[(row["strategy"], row["pair"])])
    report["status"] = "completed"
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
