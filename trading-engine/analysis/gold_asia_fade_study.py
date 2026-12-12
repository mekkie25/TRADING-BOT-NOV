"""Screen and replay Gold Asia Sweep-and-Fade variants on the saved M5 history."""

import argparse
import csv
import json
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from functools import partial
from math import isfinite
from pathlib import Path

import numpy as np
from fastapi.encoders import jsonable_encoder

from analysis.gold_first_five_conditions import (
    ENTRY_CONDITIONS, STOP_RULES, SYMBOL, TARGETS, TRAIN_SPLIT, ResearchData, Trial, entry_matches,
    full_metrics, train_rank,
)
from analysis.gold_first_five_trade_review import (
    CHECKPOINTS, Rule, TimedExitSimulator, calendar_groups, calendar_trials, summarize_rows, trade_rows,
)
from analysis.two_gs_exit_followup import (
    AsiaBoundaryReplay, DirectionalReclaimReplay, RiskTargetReplay, daily_candle_ranges, volatility_at_signals,
)
from analysis.two_gs_exit_study import (
    CHECK_START, MIN_TRADES, candles_for_run, higher_transaction_costs, saved_run, simulation_config, volatility_at_close,
)
from analysis.two_gs_profit_protection_study import ProfitProtectionSimulator, Protection, write_report
from broker.instrument_specs import get_instrument_spec
from engine.models import Direction
from engine.simulator import BacktestSimulator
from research.ai_research import StudyReplay, _period_results, _prepare_strategy


STRATEGY = "two_gs_asia_fade"
PROFILES = ("Sweep reclaim", "Second candle", "Directional reclaim")


@dataclass(frozen=True)
class AsiaTrial(Trial):
    stop: str = "Saved stop"
    target_r: float | None = None
    management: str = "Saved management"
    stop_scale: float = 1.0


BASELINE = AsiaTrial("Sweep reclaim")


class AsiaFadeData(ResearchData):
    """Reuse the Gold entry measurements with the Asia Fade's own signals."""

    def __init__(self, result_id):
        saved = saved_run(result_id)
        self.source = saved["config"]
        self.overview = saved["overview"]
        self.candles = candles_for_run(saved, SYMBOL)
        self.training = self.candles.loc[self.candles["time"] < CHECK_START]
        self.config = simulation_config(saved, SYMBOL)
        self.profiles = self.prepare_profiles({})
        self.structural_profiles = self.prepare_profiles({"sl_mode": "structural"})
        timeframe = self.source["timeframe"]
        signals = {**self.profiles["Sweep reclaim"].replay.signals, **self.profiles["Second candle"].replay.signals}
        self.volatility = volatility_at_signals(self.candles, timeframe, signals)
        self.facts = {profile: self._entry_facts(self.profiles[profile].replay.signals) for profile in PROFILES[:2]}
        self.facts["Directional reclaim"] = self.facts["Sweep reclaim"]
        self.daily_ranges = daily_candle_ranges(self.candles, timeframe, 1)
        self.weekly_ranges = volatility_at_close(self.candles, timeframe)["trailing_7_days_m5"].to_dict()
        unit = get_instrument_spec(SYMBOL).pip_size
        self.fixed_stop = (50 + float(self.source["parameters"].get("gold_spread_buffer_pips", 2))) * unit

    def prepare_profiles(self, changes):
        parameters = {**self.source["parameters"], **changes}
        reclaim = _prepare_strategy(self.candles, {**self.source, "variant": "sweep_reclaim", "parameters": parameters}, SYMBOL, {})
        second = _prepare_strategy(self.candles, {**self.source, "variant": "second_candle_confirmation", "parameters": parameters}, SYMBOL, {})
        directional = DirectionalReclaimReplay(reclaim, self.candles, self.source["timeframe"])
        return dict(zip(PROFILES, (reclaim, second, directional)))


class AsiaStudyReplay(StudyReplay):
    def __init__(self, data, trial, rule):
        profiles = data.structural_profiles if trial.stop == "Structural" else data.profiles
        super().__init__(profiles[trial.profile], {})
        self.data = data
        self.trial = trial
        self.rule = rule

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None:
            return None
        stamp = context.current_time
        facts = self.data.facts[self.trial.profile][stamp]
        early_windows = {"First 25 minutes": 25, "First 35 minutes": 35}
        if self.trial.entry in early_windows:
            allowed = facts.minutes_after_open < early_windows[self.trial.entry]
        else:
            allowed = entry_matches(self.trial.entry, facts)
        if not allowed:
            return None
        groups = calendar_groups(stamp, facts)
        if groups["weekday"] in self.rule.omit_weekdays:
            return None
        if self.rule.omit is not None:
            dimension, value = self.rule.omit
            if groups[dimension] == value:
                return None
        if self.trial.stop == "Fixed 50 strategy pips":
            signal = replace(signal, sl_mode="fixed", stop_distance=self.data.fixed_stop)
        elif self.trial.stop in ("2× recent M5 ACS", "3× today's M5 ACS", "3× weekly M5 ACS"):
            distance = {
                "2× recent M5 ACS": 2 * signal.average_candle_size,
                "3× today's M5 ACS": 3 * self.data.daily_ranges.get(stamp, np.nan),
                "3× weekly M5 ACS": 3 * self.data.weekly_ranges.get(stamp, np.nan),
            }[self.trial.stop]
            if not isfinite(distance) or distance <= 0:
                return None
            signal = replace(signal, sl_mode="volatility_scaled", stop_distance=distance)
        if self.trial.stop_scale != 1.0:
            distance = signal.stop_distance * self.trial.stop_scale
            changes = {"stop_distance": distance}
            if signal.sl_mode == "structural":
                side = 1 if signal.direction == Direction.BUY else -1
                changes["structural_stop_price"] = signal.structural_stop_price + side * (signal.stop_distance - distance)
            signal = replace(signal, **changes)
        if self.trial.target_r is not None:
            signal = replace(
                signal, tp_mode="risk_multiple", target_r_multiple=self.trial.target_r,
                partial_exit_percentages=None, break_even_rule="none", structural_target_price=None,
                target_candidates=[], fallback_target_r_multiples=[], use_r_fallback=False,
            )
        return signal


def init_worker(result_id):
    global research
    research = AsiaFadeData(result_id)


def simulate(data, trial, rule=Rule("Reference"), *, evaluation=False, higher_costs=False):
    strategy = AsiaStudyReplay(data, trial, rule)
    config = higher_transaction_costs(data.config) if higher_costs else data.config
    simulator_type, options = BacktestSimulator, {}
    if trial.management == "Break-even at 80%":
        simulator_type = ProfitProtectionSimulator
        options = {"protection": Protection(trial.management, 0.8)}
    elif trial.management == "Volatility target":
        simulator_type, options = RiskTargetReplay, {"volatility": data.volatility}
    elif trial.management in ("Opposite Asia boundary", "20% Asia boundary runner"):
        simulator_type = AsiaBoundaryReplay
        options = {"leave_runner": trial.management == "20% Asia boundary runner"}
    if rule.minutes is not None:
        class TimedAsiaStudy(TimedExitSimulator, simulator_type):
            pass

        simulator_type = TimedAsiaStudy
        options.update(minutes=rule.minutes, losing_only=rule.losing_only)
    return simulator_type(
        data.candles if evaluation else data.training, strategy, data.source["startingBalance"],
        min(data.source["riskPerTradePercent"], 1.0), symbol=SYMBOL, config=config, **options,
    ).run()


def run_trial(trial, *, evaluation=False, higher_costs=False, rule=Rule("Reference")):
    result = simulate(research, trial, rule, evaluation=evaluation, higher_costs=higher_costs)
    row = {"trial": asdict(trial), "costs": "50% higher" if higher_costs else "saved", "full": full_metrics(result)}
    if evaluation:
        row.update(_period_results(result, CHECK_START))
        row["rule"] = asdict(rule)
        row["timedExits"] = sum(trade.exit_reason == "time_exit" for trade in result.trades)
    else:
        split = _period_results(result, TRAIN_SPLIT)
        row.update(early=split["train"], year2025=split["check"])
    return row


def rank(row):
    if any(row[period]["expectancyR"] is None for period in ("early", "year2025")):
        return (False, -float("inf"), -float("inf"), -float("inf"))
    return train_rank(row)


def train_trials(pool, trials, cache, stage):
    trials = list(dict.fromkeys(trials))
    new = [trial for trial in trials if trial not in cache]
    print(f"{stage}: {len(new)} pre-2026 replays", flush=True)
    for index, (trial, row) in enumerate(zip(new, pool.map(run_trial, new)), 1):
        cache[trial] = row
        if index % 10 == 0 or index == len(new):
            print(f"{stage}: {index}/{len(new)}", flush=True)
    return sorted((cache[trial] for trial in trials), key=rank, reverse=True)


def weekday_rules(groups):
    weekdays = groups["weekday"]
    if len(weekdays) < 2:
        return []
    worst = min(weekdays, key=lambda row: row["expectancyR"])["condition"]
    recent = [row for row in weekdays if row["2026"]["trades"] >= 5]
    other_days = [row for row in weekdays if row["condition"] != worst]
    other = min(recent or other_days, key=lambda row: (row["2026"]["expectancyR"]
                if row["2026"]["expectancyR"] is not None else row["expectancyR"]))["condition"]
    if other == worst:
        other = min(other_days, key=lambda row: row["expectancyR"])["condition"]
    return [
        Rule(f"{label} · {name}", minutes, omit_weekdays=omitted)
        for label, minutes in (("No time cap", None), ("60-minute cap", 60))
        for name, omitted in (
            (f"Skip {worst}", (worst,)), (f"Skip {other}", (other,)),
            (f"Skip {worst} and {other}", (worst, other)),
        )
    ]


def run_management(trial, rule, higher_costs):
    return run_trial(trial, evaluation=True, higher_costs=higher_costs, rule=rule)


def calendar_year_returns(result, starting_equity):
    ends = {}
    previous = starting_equity
    annual = []
    for mark in result.equity_curve:
        ends[mark["time"].year] = mark["equity"]
    for year, equity in ends.items():
        annual.append({"year": year, "returnPercent": 100 * (equity / previous - 1), "netProfit": equity - previous})
        previous = equity
    return annual


def sensitivity_trials(selected):
    difference = 0.125 if selected.stop == "2× recent M5 ACS" else 0.20
    trials = [replace(selected, stop_scale=1 + change) for change in (-difference, difference)]
    if selected.target_r is not None and selected.management != "Volatility target":
        trials.extend(replace(selected, target_r=round(selected.target_r + change, 2)) for change in (-0.10, 0.10))
    if selected.entry == "First 30 minutes":
        trials.extend(replace(selected, entry=f"First {minute} minutes") for minute in (25, 35))
    if selected.entry in ("All entries", "30 minutes or later"):
        trials.extend(replace(selected, entry=f"{minute} minutes or later") for minute in (25, 35))
    return trials


def write_outputs(output, report):
    report = jsonable_encoder(report, custom_encoder={np.generic: lambda value: value.item()})
    write_report(output, report)
    fields = [
        "stage", "profile", "entry", "stop", "stop_scale", "target_r", "management", "rule", "costs",
        "period", "trades", "netReturnPercent", "expectancyR", "profitFactor", "maxDrawdownPercent", "winRate",
    ]
    with output.with_suffix(".csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        for stage, periods in (
            ("training", ("full", "early", "year2025")), ("evaluations", ("full", "train", "check")),
            ("replays", ("full", "train", "check")), ("sensitivity", ("full", "train", "check")),
        ):
            for row in report.get(stage, []):
                for period in periods:
                    writer.writerow({
                        "stage": stage, **row["trial"], "rule": row.get("rule", {}).get("name"),
                        "costs": row["costs"], "period": period, **row[period],
                    })
    with output.with_name(output.stem + "_trades.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(report["trades"][0]))
        writer.writeheader()
        writer.writerows({
            key: json.dumps(value) if isinstance(value, (dict, list)) else value
            for key, value in row.items()
        } for row in report["trades"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("news", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sensitivity", action="store_true", help="Replay neighboring settings on the saved training selection.")
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    news = json.loads(args.news.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    result_id = source["resultId"]
    if args.sensitivity:
        report = json.loads(args.output.read_text(encoding="utf-8"))
        if report["matrixId"] != matrix["jobId"] or report["sourceResultId"] != result_id:
            raise ValueError("The sensitivity study must use the original saved replay.")
        variants = sensitivity_trials(AsiaTrial(**report["selection"]))
        report["sensitivity"] = []
        with ProcessPoolExecutor(max_workers=4, initializer=init_worker, initargs=(result_id,)) as pool:
            for stress in (False, True):
                for row in pool.map(partial(run_trial, evaluation=True, higher_costs=stress), variants):
                    report["sensitivity"].append(row)
                    print(f"Asia sensitivity: {row['trial']} at {row['costs']} costs", flush=True)
        write_outputs(args.output, report)
        return
    cache = {}
    with ProcessPoolExecutor(max_workers=4, initializer=init_worker, initargs=(result_id,)) as pool:
        entries = train_trials(pool, [AsiaTrial(profile, entry) for profile in PROFILES for entry in ENTRY_CONDITIONS],
                               cache, "Asia entry screen")
        entry_leads = [AsiaTrial(**row["trial"]) for row in entries[:2]]
        contexts = list(dict.fromkeys([*entry_leads, AsiaTrial("Directional reclaim")]))
        bracket_trials = [
            replace(entry, stop=stop, target_r=target) for entry in contexts
            for stop in ("Saved stop", *STOP_RULES) for target in (None, *TARGETS)
        ]
        brackets = train_trials(pool, bracket_trials, cache, "Asia stop and target screen")
        bracket_leads = [AsiaTrial(**row["trial"]) for row in brackets[:3]]
        lead = bracket_leads[0]
        management_trials = [
            lead, replace(lead, management="Break-even at 80%"), replace(lead, management="Volatility target"),
            replace(lead, target_r=None, management="Opposite Asia boundary"),
            replace(lead, target_r=None, management="20% Asia boundary runner"),
        ]
        management = train_trials(pool, management_trials, cache, "Asia exit management screen")
        selected = AsiaTrial(**management[0]["trial"])
        print(f"Training-selected Asia setup: {selected}", flush=True)
        finalists = list(dict.fromkeys([*(AsiaTrial(profile) for profile in PROFILES), *entry_leads,
                                        *bracket_leads, *management_trials]))
        evaluations = []
        for stress in (False, True):
            evaluations.extend(pool.map(partial(run_trial, evaluation=True, higher_costs=stress), finalists))
        data = AsiaFadeData(result_id)
        original = simulate(data, BASELINE, evaluation=True)
        if original.total_trades != data.overview["totalTrades"] or abs(original.return_percent - data.overview["netReturnPercent"]) > 0.02:
            raise ValueError("The original Asia Fade replay differs from the saved result.")
        reference = simulate(data, selected, evaluation=True)
        raw_rows = trade_rows(reference, data, news, profile=selected.profile)
        groups = summarize_rows(raw_rows)
        original_groups = summarize_rows(trade_rows(original, data, news, profile=BASELINE.profile))
        annual = calendar_year_returns(reference, data.source["startingBalance"])
        rules = [
            Rule("Reference"), *(Rule(f"{minutes}-minute cap", minutes) for minutes in CHECKPOINTS),
            Rule("Close at 30 minutes if net P&L is zero or negative", 30, True),
            *weekday_rules(groups["groups"]), *calendar_trials(groups["groups"]),
        ]
        print(f"Asia exit and calendar review: {len(rules)} comparisons at each cost level", flush=True)
        replays = []
        for stress in (False, True):
            for row in pool.map(partial(run_management, selected, higher_costs=stress), rules):
                replays.append(row)
                print(f"{row['rule']['name']}: {row['costs']} costs", flush=True)
    report = {
        "label": "Prototype - unverified", "strategy": STRATEGY, "pair": SYMBOL, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": result_id,
        "trainSplit": TRAIN_SPLIT.isoformat(), "checkStart": CHECK_START.isoformat(),
        "minimumTradesPerTrainingHalf": MIN_TRADES, "selection": asdict(selected),
        "method": (
            "Screen entries then brackets and management using the weaker expectancy of two pre-2026 periods, "
            "preferring at least 30 trades per period. Compare the shortlist on the already-reviewed 2026 sample "
            "with saved costs and 50% higher spread, slippage and commission. Audit the training-selected setup "
            "and the original. Its holding-time and weekday variants are follow-up comparisons on the same data."
        ),
        "training": list(cache.values()), "entryLeads": [asdict(trial) for trial in entry_leads],
        "bracketLeads": [asdict(trial) for trial in bracket_leads], "evaluations": evaluations,
        "replays": replays, "annualSelection": annual, "diagnostics": groups,
        "originalDiagnostics": original_groups, "trades": raw_rows,
        "newsSources": news["archives"], "newsScope": news["scope"],
    }
    write_outputs(args.output, report)


if __name__ == "__main__":
    main()
