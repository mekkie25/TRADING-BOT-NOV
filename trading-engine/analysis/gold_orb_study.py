"""Replay research variants of the Gold M5 Pre-Market ORB."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor
from copy import copy
from dataclasses import asdict, replace
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

from analysis.gold_asia_fade_study import AsiaTrial, calendar_year_returns, rank, write_outputs
from analysis.gold_first_five_conditions import (
    ENTRY_CONDITIONS, SESSIONS, SYMBOL, TRAIN_SPLIT, ResearchData, entry_matches, full_metrics,
)
from analysis.gold_first_five_trade_review import (
    CHECKPOINTS, Rule, TimedExitSimulator, calendar_groups, calendar_trials, summarize_rows, trade_rows,
)
from analysis.two_gs_exit_followup import RiskTargetReplay, daily_candle_ranges, review_trades, volatility_at_signals
from analysis.two_gs_exit_study import (
    CHECK_START, candles_for_run, higher_transaction_costs, saved_run, simulation_config, volatility_at_close,
)
from analysis.two_gs_profit_protection_study import VARIANTS, ProfitProtectionSimulator
from broker.instrument_specs import get_instrument_spec
from data.bar_store import load_m1
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from engine.simulator import BacktestSimulator
from research.ai_research import StudyReplay, _period_results, _prepare_strategy


STRATEGY = "two_gs_pre_market_orb"
BASELINE = AsiaTrial("30-minute box")
TWO_CLOSES = "30-minute box, second close"
BOX_STOP = "30-minute box, opposite-edge stop"
ORB_SESSIONS = {**SESSIONS, "Gold pre-market": ("Africa/Johannesburg", 180)}


def second_close_profile(original, candles, parameters):
    """Wait for the next contiguous M5 close outside the same range."""
    profile = copy(original)
    profile.signals = {}
    bar = TIMEFRAME_LENGTHS["M5"]
    next_closes = dict(zip(candles["time"] + bar, candles["close"]))
    window = int(parameters.get("entry_window_min", 90))
    buffer_pips = float(parameters.get("gold_spread_buffer_pips", 2))
    buffer_price = get_instrument_spec(SYMBOL).pip_size * buffer_pips
    buffer_acs = float(parameters.get("structural_buffer_acs", 0.25))
    for stamp, signal in original.signals.items():
        when = stamp + bar
        close, trail = next_closes.get(when), original.stops.get(when)
        if close is None or trail is None or when in original.kills:
            continue
        zone, opening = ORB_SESSIONS[signal.session]
        local = when.astimezone(ZoneInfo(zone))
        if local.hour * 60 + local.minute > opening + window:
            continue
        side = 1 if signal.direction == Direction.BUY else -1
        if side * (close - signal.close_exit_level) <= 0:
            continue
        stop = trail - side * (buffer_acs * signal.average_candle_size + buffer_price)
        distance = side * (close - stop)
        if distance > 0:
            profile.signals[when] = replace(signal, structural_stop_price=stop, stop_distance=distance)
    return profile


class OrbData(ResearchData):
    def __init__(self, result_id):
        saved = saved_run(result_id)
        self.source = saved["config"]
        self.overview = saved["overview"]
        self.candles = candles_for_run(saved, SYMBOL)
        self.training = self.candles.loc[self.candles["time"] < CHECK_START]
        self.config = simulation_config(saved, SYMBOL)
        self.profiles = {
            f"{minutes}-minute box": _prepare_strategy(
                self.candles, {**self.source, "variant": f"pre_market_{minutes}m"}, SYMBOL, {},
            )
            for minutes in (30, 15, 5)
        }
        parameters = self.source["parameters"]
        self.profiles[TWO_CLOSES] = second_close_profile(self.profiles[BASELINE.profile], self.candles, parameters)
        self.profiles[BOX_STOP] = _prepare_strategy(
            self.candles, {**self.source, "parameters": {**parameters, "orb_stop": "box"}}, SYMBOL, {},
        )
        stamps = set().union(*(profile.signals for profile in self.profiles.values()))
        self.volatility = volatility_at_signals(self.candles, "M5", stamps)
        self.facts = {name: self._entry_facts(profile.signals, ORB_SESSIONS) for name, profile in self.profiles.items()}
        self.ranges = {
            "today": daily_candle_ranges(self.candles, "M5", 1),
            "today + previous trading date": daily_candle_ranges(self.candles, "M5", 2),
            "trailing 7 days": volatility_at_close(self.candles)["trailing_7_days_m5"].to_dict(),
        }
        self.fixed_stop = get_instrument_spec(SYMBOL).pip_size * (80 + float(parameters.get("gold_spread_buffer_pips", 2)))


STOP_RULES = ("Saved stop", "Fixed 80 pips", "2× recent M5 ACS", *(
    f"{multiple}× {basis}" for basis in ("today", "today + previous trading date", "trailing 7 days")
    for multiple in (1, 3)
))


class OrbReplay(StudyReplay):
    fixed_stop_label = "Fixed 80 pips"

    def __init__(self, data, trial, rule):
        super().__init__(data.profiles[trial.profile], {}, style="bracket" if trial.management == "Bracket only" else "managed")
        self.data, self.trial, self.rule = data, trial, rule

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None:
            return None
        stamp = context.current_time
        facts = self.data.facts[self.trial.profile][stamp]
        if self.trial.entry == "Gold pre-market only":
            allowed = facts.session == "Gold pre-market"
        else:
            allowed = entry_matches(self.trial.entry, facts)
        if not allowed:
            return None
        groups = calendar_groups(stamp, facts)
        if groups["weekday"] in self.rule.omit_weekdays:
            return None
        if self.rule.omit is not None and groups[self.rule.omit[0]] == self.rule.omit[1]:
            return None
        changes = {}
        stop = self.trial.stop
        if stop == self.fixed_stop_label:
            changes.update(sl_mode="fixed", stop_distance=self.data.fixed_stop)
        elif stop != "Saved stop":
            multiple, _, basis = stop.partition("× ")
            size = signal.average_candle_size if basis == "recent M5 ACS" else self.data.ranges[basis].get(stamp)
            if size is None or not 0 < size < float("inf"):
                return None
            changes.update(sl_mode="volatility_scaled", stop_distance=float(multiple) * size)
        if self.trial.target_r is not None:
            changes.update(tp_mode="risk_multiple", target_r_multiple=self.trial.target_r)
        if self.style == "bracket":
            changes["close_exit_level"] = None
        return replace(signal, **changes) if changes else signal


def init_worker(result_id):
    global research
    research = OrbData(result_id)


def simulate(data, trial, rule, *, full=False, stress=False, replay_type=OrbReplay):
    strategy = replay_type(data, trial, rule)
    config = higher_transaction_costs(data.config) if stress else data.config
    simulator, options = BacktestSimulator, {}
    if trial.management == "Volatility target":
        simulator, options = RiskTargetReplay, {"volatility": data.volatility}
    protections = {protection.name: protection for protection in VARIANTS}
    if trial.management in protections:
        simulator, options = ProfitProtectionSimulator, {"protection": protections[trial.management]}
    if rule.minutes is not None:
        class TimedOrbReplay(TimedExitSimulator, simulator):
            pass

        simulator = TimedOrbReplay
        options.update(minutes=rule.minutes, losing_only=rule.losing_only)
    return simulator(
        data.candles if full else data.training, strategy, data.source["startingBalance"],
        min(data.source["riskPerTradePercent"], 1.0), symbol=SYMBOL, config=config, **options,
    ).run()


REFERENCE = Rule("Reference")


def replay(task):
    return replay_case(research, task)


def replay_case(data, task, replay_type=OrbReplay):
    trial, rule, full, stress = task
    result = simulate(data, trial, rule, full=full, stress=stress, replay_type=replay_type)
    row = {"trial": asdict(trial), "costs": "50% higher" if stress else "saved", "full": full_metrics(result)}
    if full:
        row.update(_period_results(result, CHECK_START))
        row["rule"] = asdict(rule)
        row["annual"] = calendar_year_returns(result, data.source["startingBalance"])
    else:
        periods = _period_results(result, TRAIN_SPLIT)
        row.update(early=periods["train"], year2025=periods["check"])
    return row


def screen(pool, cache, title, trials, *, worker=replay):
    new = list(dict.fromkeys(trial for trial in trials if trial not in cache))
    print(f"{title}: {len(new)} pre-2026 replays", flush=True)
    for i, (trial, row) in enumerate(zip(new, pool.map(worker, [(t, REFERENCE, False, False) for t in new])), 1):
        cache[trial] = row
        if i % 10 == 0 or i == len(new):
            print(f"{title}: {i}/{len(new)}", flush=True)
    return sorted(dict.fromkeys(trials), key=lambda trial: rank(cache[trial]), reverse=True)


def evaluate(pool, title, cases, *, worker=replay):
    tasks = [(trial, rule, True, stress) for trial, rule in cases for stress in (False, True)]
    print(f"{title}: {len(tasks)} full replays", flush=True)
    rows = []
    for i, row in enumerate(pool.map(worker, tasks), 1):
        rows.append(row)
        if i % 10 == 0 or i == len(tasks):
            print(f"{title}: {i}/{len(tasks)}", flush=True)
    return rows


def calendar_rules(groups):
    """Select weekday omissions from the two training periods."""
    eligible = [
        row for row in groups["weekday"] if
        all(row[period]["trades"] >= 5 for period in ("before 2025", "2025"))
    ]
    days = tuple(row["condition"] for row in sorted(
        eligible, key=lambda row: sum(row[period]["expectancyR"] for period in ("before 2025", "2025")),
    )[:2] if all(row[period]["expectancyR"] < 0 for period in ("before 2025", "2025")))
    omissions = list(dict.fromkeys([*((day,) for day in days), days])) if days else []
    return [
        Rule(f"{label}, skip {' and '.join(omit)}", minutes, omit_weekdays=omit)
        for label, minutes in (("Uncapped", None), ("60-minute cap", 60))
        for omit in omissions
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("news", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    news = json.loads(args.news.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    result_id = source["resultId"]
    cache = {}
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(result_id,)) as pool:
        profiles = [replace(BASELINE, profile=name) for name in (BASELINE.profile, "15-minute box", "5-minute box", TWO_CLOSES, BOX_STOP)]
        entries = screen(pool, cache, "Entry screen", [
            replace(trial, entry=entry) for trial in profiles
            for entry in (*ENTRY_CONDITIONS, "Gold pre-market only")
        ])
        seeds = list(dict.fromkeys((entries[0], BASELINE)))
        brackets = screen(pool, cache, "Stop and target screen", [
            replace(trial, stop=stop, target_r=target)
            for trial in seeds for stop in STOP_RULES for target in (None, 0.75, 1.0, 1.5, 2.0)
        ])
        lead = brackets[0]
        bracket_seed = next(trial for trial in brackets if trial.target_r is not None)
        management = screen(pool, cache, "Management screen", [
            lead, bracket_seed, replace(bracket_seed, management="Bracket only"),
            replace(bracket_seed, target_r=1.0, management="Volatility target"),
            *(replace(bracket_seed, management=protection.name) for protection in VARIANTS),
        ])
        selected = management[0]
        print(f"Training selection: {selected}", flush=True)
        finalists = list(dict.fromkeys([*profiles, *entries[:3], *brackets[:4], *management]))
        evaluations = evaluate(pool, "Shortlist", [(trial, REFERENCE) for trial in finalists])
        data = OrbData(result_id)
        original = simulate(data, BASELINE, REFERENCE, full=True)
        if original.total_trades != data.overview["totalTrades"] or abs(original.return_percent - data.overview["netReturnPercent"]) > 0.02:
            raise ValueError("Original Gold ORB replay differs from the saved baseline.")
        selected_result = simulate(data, selected, REFERENCE, full=True)
        rows = trade_rows(selected_result, data, news, selected.profile)
        groups = summarize_rows(rows)
        original_groups = summarize_rows(trade_rows(original, data, news, BASELINE.profile))
        minute = load_m1(SYMBOL)[["time", "open", "high", "low"]]
        paths = {name: review_trades(result, minute, data.config, "M5")
                 for name, result in (("baseline", original), ("selection", selected_result))}
        rules = [
            *(Rule(f"{n}-minute cap", n) for n in CHECKPOINTS),
            Rule("Close after 30 minutes if net P&L is zero or negative", 30, True),
            *calendar_rules(groups["groups"]), *calendar_trials(groups["groups"]),
        ]
        replays = evaluate(pool, "Holding time and calendar", [(selected, rule) for rule in rules])
        nearby = []
        if selected.target_r is not None and selected.management != "Volatility target":
            nearby.extend(replace(selected, target_r=round(selected.target_r + shift, 2)) for shift in (-0.10, 0.10))
        if selected.stop not in ("Saved stop", "Fixed 80 pips"):
            multiple, _, basis = selected.stop.partition("× ")
            nearby.extend(replace(selected, stop=f"{float(multiple) * ratio:g}× {basis}") for ratio in (0.8, 1.2))
        sensitivity = evaluate(pool, "Nearby settings", [(trial, REFERENCE) for trial in nearby])
    report = {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": result_id,
        "firstBar": data.candles["time"].iat[0], "lastBar": data.candles["time"].iat[-1],
        "method": ("Rank by the weaker expectancy before 2025 and during 2025, preferring 30+ trades in both. "
                   "Use 2026 as a previously reviewed comparison. News labels describe tracked US releases only. "
                   "The research second-close profile keeps breakout ACS and uses the new close and SuperTrend."),
        "selection": asdict(selected), "training": list(cache.values()), "evaluations": evaluations,
        "replays": replays, "sensitivity": sensitivity, "diagnostics": groups,
        "originalDiagnostics": original_groups, "exitReview": paths, "trades": rows,
        "newsScope": news["scope"], "newsSources": news["archives"],
    }
    write_outputs(args.output, report)


if __name__ == "__main__":
    main()

