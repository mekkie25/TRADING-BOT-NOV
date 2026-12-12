"""Research the Gold M5 daily pivot break-and-retest and its existing macro variants."""

import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from functools import partial
from math import isclose
from pathlib import Path

from fastapi.encoders import jsonable_encoder

from analysis.gold_asia_fade_study import AsiaTrial, calendar_year_returns, write_outputs
from analysis.gold_first_five_conditions import SYMBOL, TRAIN_SPLIT, ResearchData, full_metrics
from analysis.gold_first_five_trade_review import CHECKPOINTS, Rule, calendar_trials, group_stats, summarize_rows, trade_rows
from analysis.gold_orb_study import REFERENCE, OrbReplay, evaluate, replay_case, screen, simulate
from analysis.two_gs_exit_followup import daily_candle_ranges, review_trades, volatility_at_signals
from analysis.two_gs_exit_study import CHECK_START, candles_for_run, saved_run, simulation_config, volatility_at_close
from analysis.two_gs_profit_protection_study import VARIANTS
from analytics.backtest_analysis import _market_structure
from broker.instrument_specs import get_instrument_spec
from data.bar_store import load_m1
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from research.ai_research import _period_results, _prepare_strategy
from strategies.two_gs_pivot_retest import CONFIRMED_FIRST_PIVOT, prepared_levels


STRATEGY = "two_gs_pivot_retest"
BASELINE = AsiaTrial("Daily pivot, two closes")
PROFILES = {
    BASELINE.profile: ("daily_break_and_retest", {}),
    "Daily pivot, one close": ("daily_break_and_retest", {"hold_candles": 1}),
    "Daily pivot, three closes": ("daily_break_and_retest", {"hold_candles": 3}),
    "Weekly pivot bounce": ("weekly_pivot_bounce", {}),
    "Monthly S1/R1 bounce": ("monthly_s1_r1_bounce", {}),
}
CONFIRMED_DEFAULT = "Daily confirmed, High and days 1–20"
NO_QUALITY_FILTERS = {"pivot_high_volatility_only": False, "pivot_last_entry_day": 31}
CONFIRMED_PROFILES = {
    BASELINE.profile: PROFILES[BASELINE.profile],
    "Daily confirmed, original bracket": (
        CONFIRMED_FIRST_PIVOT, {**NO_QUALITY_FILTERS, "sl_mode": "structural", "tp_mode": "structural"},
    ),
    "Daily confirmed, structural stop and 2R": (
        CONFIRMED_FIRST_PIVOT, {**NO_QUALITY_FILTERS, "sl_mode": "structural"},
    ),
    "Daily confirmed, no volatility or date filter": (CONFIRMED_FIRST_PIVOT, NO_QUALITY_FILTERS),
    "Daily confirmed, High only": (CONFIRMED_FIRST_PIVOT, {"pivot_last_entry_day": 31}),
    "Daily confirmed, days 1–20 only": (CONFIRMED_FIRST_PIVOT, {"pivot_high_volatility_only": False}),
    CONFIRMED_DEFAULT: (CONFIRMED_FIRST_PIVOT, {}),
    "Daily confirmed, both filters and structural stop": (CONFIRMED_FIRST_PIVOT, {"sl_mode": "structural"}),
    "Daily confirmed, both filters and two-date stop": (CONFIRMED_FIRST_PIVOT, {"pivot_stop_acs_days": 2}),
    "Daily confirmed, one close and both filters": (CONFIRMED_FIRST_PIVOT, {"hold_candles": 1}),
}
FIXED_STOP = "Fixed 45 strategy pips"
SAVED_STOP = "Saved stop"
STOP_RULES = (SAVED_STOP, FIXED_STOP, "2× recent M5 ACS", "3× today", "3× today + previous trading date", "3× trailing 7 days")
FILTERS = {
    "First 30 minutes": lambda row: row["minutesAfterOpen"] <= 30,
    "After first 30 minutes": lambda row: row["minutesAfterOpen"] > 30,
    "Buy only": lambda row: row["direction"] == "BUY",
    "Sell only": lambda row: row["direction"] == "SELL",
    "First daily pivots only": lambda row: row["pivotKey"] in ("R1", "S1"),
    "At least two confluences": lambda row: row["confluenceCount"] >= 2,
    "200 EMA agreement": lambda row: "200 EMA" in row["confluences"],
    "VWAP and daily open agree": lambda row: {"VWAP", "Daily Flip"}.issubset(row["confluences"]),
    "Advancing confirmation": lambda row: row["advanceAcs"] > 0,
    "Strong confirmation body": lambda row: row["bodyAcs"] >= 0.5,
    "Close within half a candle range of pivot": lambda row: row["distanceFromPivotAcs"] <= 0.5,
    "Stop spans at least half a candle range": lambda row: row["initialStopAcs"] >= 0.5,
    "High or Extreme volatility": lambda row: row["volatility"] in ("High", "Extreme"),
    "Ranging market": lambda row: row["market"] == "Ranging",
    "Trending or breakout market": lambda row: row["market"] in ("Trending", "Breakout"),
}
FOLLOWUP_ENTRY = "First daily pivots and advancing confirmation"
FILTERS[FOLLOWUP_ENTRY] = lambda row: (
    FILTERS["First daily pivots only"](row) and FILTERS["Advancing confirmation"](row)
)


def prepare_profile(item, *, candles, source):
    name, (variant, changes) = item
    parameters = {**source["parameters"], **changes}
    strategy = _prepare_strategy(candles, {**source, "variant": variant, "parameters": parameters}, SYMBOL, {})
    print(f"{name}: {len(strategy.replay.signals)} eligible signals", flush=True)
    return name, strategy


def retest_measurements(signal, candle, previous_close):
    opening, close = candle
    side = 1 if signal.direction == Direction.BUY else -1
    acs = signal.average_candle_size
    return {
        "advanceAcs": side * (close - previous_close) / acs,
        "bodyAcs": side * (close - opening) / acs,
        "distanceFromPivotAcs": side * (close - signal.close_exit_level) / acs,
        "initialStopAcs": signal.stop_distance / acs,
        "targetDistanceR": signal.target_distance / signal.stop_distance,
    }


class PivotData(ResearchData):
    def __init__(self, saved, candles, profiles):
        self.source, self.overview = saved["config"], saved["overview"]
        self.candles = candles
        self.training = candles.loc[candles["time"] < CHECK_START]
        self.config = simulation_config(saved, SYMBOL)
        self.profiles = profiles
        signals = {name: strategy.replay.signals for name, strategy in profiles.items()}
        self.volatility = volatility_at_signals(candles, "M5", set().union(*signals.values()))
        self.facts = {name: self._entry_facts(by_time) for name, by_time in signals.items()}
        self.ranges = {
            "today": daily_candle_ranges(candles, "M5", 1),
            "today + previous trading date": daily_candle_ranges(candles, "M5", 2),
            "trailing 7 days": volatility_at_close(candles)["trailing_7_days_m5"].to_dict(),
        }
        self.fixed_stop = get_instrument_spec(SYMBOL).pip_size * (
            45 + float(self.source["parameters"].get("gold_spread_buffer_pips", 2))
        )
        broker_day = (candles["time"].dt.tz_convert("America/New_York").dt.tz_localize(None) + TIMEFRAME_LENGTHS["H1"] * 7).dt.normalize()
        daily = prepared_levels(candles, broker_day, "M5")
        positions = dict(zip(candles["time"] + TIMEFRAME_LENGTHS["M5"], range(len(candles))))
        ranges = candles["high"] - candles["low"]
        acs = ranges.rolling(20).mean().to_numpy()
        opening, close, ranges = candles["open"].to_numpy(), candles["close"].to_numpy(), ranges.to_numpy()
        self.evidence = {}
        for name, by_time in signals.items():
            metrics = {}
            for stamp, signal in by_time.items():
                index = positions[stamp]
                candle = opening[index], close[index]
                facts = self.facts[name][stamp]
                key = next(
                    (column for column in ("R1", "S1", "R2", "S2", "R3")
                     if isclose(daily[column].iat[index], signal.close_exit_level, rel_tol=0, abs_tol=1e-8)),
                    "Macro level",
                ) if name.startswith("Daily") else "Macro level"
                metrics[stamp] = {
                    "pivotKey": key, "pivotPrice": signal.close_exit_level,
                    "confluenceCount": signal.confluence_count, "confluences": signal.confluence_reasons,
                    "minutesAfterOpen": facts.minutes_after_open, "direction": facts.direction, "volatility": facts.volatility,
                    "market": _market_structure(close, ranges, acs, index),
                    **retest_measurements(signal, candle, close[index - 1]),
                }
            self.evidence[name] = metrics


class PivotReplay(OrbReplay):
    fixed_stop_label = FIXED_STOP

    def __init__(self, data, trial, rule):
        self.entry_filter = FILTERS.get(trial.entry)
        super().__init__(data, replace(trial, entry=BASELINE.entry) if self.entry_filter else trial, rule)

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None:
            return None
        if self.entry_filter is not None and not self.entry_filter(self.data.evidence[self.trial.profile][context.current_time]):
            return None
        if self.trial.stop_scale != 1.0:
            distance = signal.stop_distance * self.trial.stop_scale
            side = 1 if signal.direction == Direction.BUY else -1
            signal = replace(
                signal, stop_distance=distance,
                structural_stop_price=signal.structural_stop_price - side * (distance - signal.stop_distance),
            )
        return signal


def init_worker(data):
    global research
    research = data


def replay(task):
    return replay_case(research, task, PivotReplay)


def supported(rows, cache):
    """Prefer enough trades in each pre-2026 slice before comparing expectancy."""
    return sorted(rows, key=lambda trial: min(
        cache[trial][period]["trades"] for period in ("early", "year2025")
    ) >= 12, reverse=True)


def select_trials(pool):
    cache = {}
    profiles = [replace(BASELINE, profile=name) for name in PROFILES]
    entries = screen(pool, cache, "Pivot entry screen", [
        *profiles, *(replace(trial, entry=condition)
                     for trial in profiles[:3] for condition in FILTERS if condition != FOLLOWUP_ENTRY),
    ], worker=replay)
    daily = supported([trial for trial in entries if trial.profile.startswith("Daily")], cache)
    seeds = list(dict.fromkeys((BASELINE, daily[0])))
    brackets = screen(pool, cache, "Pivot stop and target screen", [
        replace(trial, stop=stop, target_r=target)
        for trial in seeds for stop in STOP_RULES for target in (None, 0.75, 1.0, 1.5, 2.0, 3.0)
    ], worker=replay)
    brackets = supported(brackets, cache)
    lead = brackets[0]
    managed = screen(pool, cache, "Pivot management screen", [
        lead, replace(lead, management="Bracket only"), replace(lead, target_r=1.0, management="Volatility target"),
        *(replace(lead, management=protection.name) for protection in VARIANTS),
    ], worker=replay)
    finalists = list(dict.fromkeys([*profiles, *daily[:4], *brackets[:5], *managed]))
    return cache, finalists, supported(managed, cache)[0]


def measurements(result, data, news, profile):
    rows = trade_rows(result, data, news, profile)
    for trade, row in zip(result.trades, rows, strict=True):
        row.update(data.evidence[profile][trade.signal_time], signalAt=trade.signal_time)
    return rows


def loss_groups(rows):
    groups = {}
    for field in ("pivotKey", "confluenceCount", "market", "exitReason"):
        groups[field] = [
            {"condition": value, **group_stats([row for row in rows if row[field] == value])}
            for value in sorted({row[field] for row in rows})
        ]
    for label, field, threshold in (
        ("advancingConfirmation", "advanceAcs", 0.0),
        ("stopAtLeastHalfAcs", "initialStopAcs", 0.5),
        ("targetAtLeastTwoR", "targetDistanceR", 2.0),
    ):
        groups[label] = {
            "belowOrEqual": group_stats([row for row in rows if row[field] <= threshold]),
            "above": group_stats([row for row in rows if row[field] > threshold]),
        }
    return groups


def export_signals(path, data, result, trial):
    evidence = data.evidence[trial.profile]
    filled = {trade.signal_time: trade for trade in result.trades}
    skipped = {item["signal_time"]: item["reason"] for item in result.skipped_signals}
    entry_filter = FILTERS.get(trial.entry)
    rows = []
    for stamp, facts in sorted(evidence.items()):
        trade = filled.get(stamp)
        rows.append({
            "signalAt": stamp.isoformat(), "strategy": STRATEGY, "pair": SYMBOL, "timeframe": "M5",
            "originProfile": trial.profile, "entryFilter": trial.entry, "stopMode": trial.stop, "fixedTargetR": trial.target_r,
            **facts, "confluences": " | ".join(facts["confluences"]),
            "passesEntryFilter": entry_filter is None or entry_filter(facts),
            "replayStatus": "filled" if trade else skipped.get(stamp, "unfilled"),
            "replayNetPnl": trade.pnl if trade else None, "replayNetR": trade.r_multiple if trade else None,
        })
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(jsonable_encoder(rows))


def run_loss_followup(args, source, data):
    report = json.loads(args.output.read_text(encoding="utf-8"))
    if report["sourceResultId"] != source["resultId"] or report["strategy"] != STRATEGY:
        raise ValueError("The loss follow-up requires the matching Gold pivot study.")
    matched = replace(BASELINE, entry=FOLLOWUP_ENTRY)
    daily_stop = replace(matched, stop="3× today", target_r=2.0)
    trials = [
        replace(BASELINE, entry="First daily pivots only"),
        replace(BASELINE, entry="Advancing confirmation"),
        matched, replace(matched, target_r=2.0), daily_stop,
        replace(daily_stop, target_r=1.0), replace(daily_stop, target_r=1.0, management="Volatility target"),
        replace(daily_stop, management="BE 70% + lock 10% at 80%"),
    ]
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        comparison = evaluate(pool, "Pivot loss-pattern follow-up", [
            (trial, Rule("Loss-pattern follow-up")) for trial in trials
        ], worker=replay)
    report["replays"] = [row for row in report["replays"] if row["rule"]["name"] != "Loss-pattern follow-up"]
    report["replays"].extend(comparison)
    report["lossFollowupMethod"] = (
        "After reviewing the baseline losses, compare first daily pivots and advancing confirmations separately "
        "and together on the original two-close profile. These exploratory tests use the same three-year history."
    )
    write_outputs(args.output, report)


def replay_implemented_profile(task):
    trial, rule, full, stress = task
    result = simulate(research, trial, rule, full=full, stress=stress, replay_type=PivotReplay)
    return {
        "trial": asdict(trial), "rule": asdict(rule), "costs": "50% higher" if stress else "saved",
        "full": full_metrics(result), **_period_results(result, CHECK_START),
        "annual": calendar_year_returns(result, research.source["startingBalance"]),
        "wins": result.wins, "losses": result.losses, "netProfit": result.net_profit,
        "exits": dict(Counter(trade.exit_reason for trade in result.trades)),
    }


def run_implemented_variant(args, matrix, source, data, news):
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        evaluations = evaluate(pool, "Implemented Gold pivot variant", [
            (AsiaTrial(name), REFERENCE) for name in CONFIRMED_PROFILES
        ], worker=replay_implemented_profile)
    baseline = evaluations[0]["full"]
    if baseline["trades"] != data.overview["totalTrades"] or abs(baseline["netReturnPercent"] - data.overview["netReturnPercent"]) > 0.02:
        raise ValueError("The native Gold pivot rerun did not reproduce the original baseline.")
    trial = AsiaTrial(CONFIRMED_DEFAULT)
    result = simulate(data, trial, REFERENCE, full=True, replay_type=PivotReplay)
    rows = measurements(result, data, news, trial.profile)
    write_outputs(args.output, {
        "label": "Prototype - unverified", "strategy": STRATEGY, "symbol": SYMBOL, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "firstBar": data.candles["time"].iat[0], "lastBar": data.candles["time"].iat[-1],
        "method": ("Use the actual registered variant. Compare the original, the first-pivot and advancing-close rules, "
                   "the two filters independently and together, and alternative stops and confirmation lengths. "
                   "The previously reviewed 2026 slice is a comparison."),
        "variantDefaults": {
            "hold_candles": 2, "pivot_high_volatility_only": True, "pivot_last_entry_day": 20,
            "sl_mode": "volatility_scaled", "sl_multiple": 3.0, "pivot_stop_acs_days": 1,
            "tp_mode": "risk_multiple", "target_r": 2.0,
        },
        "profiles": CONFIRMED_PROFILES, "evaluations": evaluations, "trades": rows,
    })
    export_signals(args.output.with_name(args.output.stem + "_signals.csv"), data, result, trial)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("news", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--loss-followup", action="store_true")
    mode.add_argument("--implemented-variant", action="store_true")
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    news = json.loads(args.news.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    saved = saved_run(source["resultId"])
    candles = candles_for_run(saved, SYMBOL)
    definitions = CONFIRMED_PROFILES if args.implemented_variant else PROFILES
    if args.loss_followup:
        definitions = {BASELINE.profile: PROFILES[BASELINE.profile]}
    print(f"Preparing {', '.join(definitions)}", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        profiles = dict(pool.map(partial(prepare_profile, candles=candles, source=saved["config"]), definitions.items()))
    data = PivotData(saved, candles, profiles)
    if args.loss_followup:
        run_loss_followup(args, source, data)
        return
    if args.implemented_variant:
        run_implemented_variant(args, matrix, source, data, news)
        return
    baseline = simulate(data, BASELINE, REFERENCE, full=True, replay_type=PivotReplay)
    if baseline.total_trades != data.overview["totalTrades"] or abs(baseline.return_percent - data.overview["netReturnPercent"]) > 0.02:
        raise ValueError("Gold Pivot Break-and-Retest did not reproduce the original replay.")
    print(f"Baseline matched: {baseline.total_trades} trades, {baseline.losses} losses, {baseline.return_percent:+.2f}%", flush=True)

    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        cache, finalists, selected = select_trials(pool)
        print(f"Training selection: {selected}", flush=True)
        result = simulate(data, selected, REFERENCE, full=True, replay_type=PivotReplay)
        rows = measurements(result, data, news, selected.profile)
        base_rows = measurements(baseline, data, news, BASELINE.profile)
        diagnostics = summarize_rows(rows)
        rules = [
            *(Rule(f"{minutes}-minute cap", minutes) for minutes in CHECKPOINTS),
            Rule("Close at 30 minutes if net P&L is zero or negative", 30, True),
            *calendar_trials(diagnostics["groups"]),
        ]
        evaluations = evaluate(pool, "Pivot shortlist", [(trial, REFERENCE) for trial in finalists], worker=replay)
        replays = evaluate(pool, "Pivot timing and calendar", [(selected, rule) for rule in rules], worker=replay)
        nearby = [replace(selected, stop_scale=scale) for scale in (0.8, 1.2)] if selected.stop == SAVED_STOP else []
        if selected.target_r is not None and selected.management != "Volatility target":
            nearby.extend(replace(selected, target_r=round(selected.target_r + shift, 2)) for shift in (-0.25, 0.25))
        sensitivity = evaluate(pool, "Pivot nearby settings", [(trial, REFERENCE) for trial in nearby], worker=replay)

    minute = load_m1(SYMBOL)[["time", "open", "high", "low"]]
    paths = {label: review_trades(run, minute, data.config, "M5")
             for label, run in (("baseline", baseline), ("selection", result))}
    write_outputs(args.output, {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "firstBar": candles["time"].iat[0], "lastBar": candles["time"].iat[-1],
        "method": ("Rank on expectancy in the weaker of the two pre-2026 slices, preferring sufficient trades. "
                   "Use the previously reviewed 2026 slice as a comparison. Weekly and monthly bounces are native "
                   "variants and have different entry triggers from daily break-and-retest."),
        "selection": asdict(selected), "baselineExits": dict(Counter(trade.exit_reason for trade in baseline.trades)),
        "baselineOutcome": {"wins": baseline.wins, "losses": baseline.losses, **full_metrics(baseline)},
        "selectionOutcome": {"wins": result.wins, "losses": result.losses, **full_metrics(result)},
        "training": list(cache.values()), "evaluations": evaluations, "replays": replays, "sensitivity": sensitivity,
        "baselineDiagnostics": summarize_rows(base_rows), "baselineLossGroups": loss_groups(base_rows),
        "diagnostics": diagnostics, "lossGroups": loss_groups(rows), "exitReview": paths, "trades": rows,
        "newsScope": news["scope"], "newsSources": news["archives"],
    })
    export_signals(args.output.with_name(args.output.stem + "_signals.csv"), data, result, selected)


if __name__ == "__main__":
    main()

