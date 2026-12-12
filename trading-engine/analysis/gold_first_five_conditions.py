"""Screen Gold First 5-Minute Candle Fade conditions on the saved M5 history."""

import argparse
import csv
import json
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from fastapi.encoders import jsonable_encoder

from analysis.two_gs_exit_followup import (
    DirectionalReclaimReplay, RiskTargetReplay, daily_candle_ranges, volatility_at_signals,
)
from analysis.two_gs_exit_study import (
    CHECK_START, MIN_TRADES, candles_for_run, higher_transaction_costs, saved_run,
    simulation_config, volatility_at_close,
)
from analysis.two_gs_profit_protection_study import ProfitProtectionSimulator, Protection, write_report
from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from engine.simulator import BacktestSimulator
from research.ai_research import StudyReplay, _period_results, _prepare_strategy


STRATEGY = "two_gs_first_five_fade"
SYMBOL = "XAUUSD"
TRAIN_SPLIT = datetime(2025, 1, 1, tzinfo=timezone.utc)
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
SESSIONS = {"London": ("Europe/London", 480), "New York": ("America/New_York", 570)}
JOHANNESBURG = ZoneInfo("Africa/Johannesburg")
PROFILES = ("Touch", "Close back inside", "Directional reclaim")
ENTRY_CONDITIONS = (
    "All entries", "London only", "New York only", "Buy only", "Sell only",
    "London buys", "London sells", "New York buys", "New York sells",
    "First 30 minutes", "30 minutes or later", "High or extreme volatility",
    "Low or normal volatility", "Candle body at least 50%", "Setup stop at least 2 ACS",
    *(f"Skip {day}" for day in WEEKDAYS),
)
STOP_RULES = ("Structural", "Fixed 50 strategy pips", "2× recent M5 ACS", "3× today's M5 ACS", "3× weekly M5 ACS")
TARGETS = (0.75, 1.0, 1.5, 2.0)
LATE_ENTRY_MINUTES = {"25 minutes or later": 25, "30 minutes or later": 30, "35 minutes or later": 35}
RECENT_STOP_MULTIPLES = {"1.75× recent M5 ACS": 1.75, "2× recent M5 ACS": 2, "2.25× recent M5 ACS": 2.25}


@dataclass(frozen=True)
class Trial:
    profile: str
    entry: str = "All entries"
    stop: str = "Structural"
    target_r: float = 1.0
    management: str = "Fixed target"


@dataclass(frozen=True)
class EntryFacts:
    session: str
    direction: str
    weekday: str
    minutes_after_open: int
    volatility: str
    body_fraction: float
    stop_acs: float


def entry_matches(condition, facts):
    if condition == "All entries":
        return True
    if condition in LATE_ENTRY_MINUTES:
        return facts.minutes_after_open >= LATE_ENTRY_MINUTES[condition]
    filters = {
        "London only": facts.session == "London",
        "New York only": facts.session == "New York",
        "Buy only": facts.direction == "BUY",
        "Sell only": facts.direction == "SELL",
        "London buys": (facts.session, facts.direction) == ("London", "BUY"),
        "London sells": (facts.session, facts.direction) == ("London", "SELL"),
        "New York buys": (facts.session, facts.direction) == ("New York", "BUY"),
        "New York sells": (facts.session, facts.direction) == ("New York", "SELL"),
        "First 30 minutes": facts.minutes_after_open < 30,
        "High or extreme volatility": facts.volatility in ("High", "Extreme"),
        "Low or normal volatility": facts.volatility in ("Low", "Normal"),
        "Candle body at least 50%": facts.body_fraction >= 0.5,
        "Setup stop at least 2 ACS": facts.stop_acs >= 2,
    }
    if condition.startswith("Skip "):
        return facts.weekday != condition.removeprefix("Skip ")
    return filters[condition]


class EntryAndExitReplay(StudyReplay):
    def __init__(self, strategy, trial, facts, daily_ranges, weekly_ranges, fixed_stop):
        super().__init__(strategy, {})
        self.trial = trial
        self.facts = facts
        self.daily_ranges = daily_ranges
        self.weekly_ranges = weekly_ranges
        self.fixed_stop = fixed_stop

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None:
            return None
        stamp = context.current_time
        if not entry_matches(self.trial.entry, self.facts[stamp]):
            return None
        changes = {"target_r_multiple": self.trial.target_r}
        if self.trial.stop == "Fixed 50 strategy pips":
            changes.update(sl_mode="fixed", stop_distance=self.fixed_stop)
        elif self.trial.stop != "Structural":
            if self.trial.stop in RECENT_STOP_MULTIPLES:
                distance = RECENT_STOP_MULTIPLES[self.trial.stop] * signal.average_candle_size
            else:
                ranges = {"3× today's M5 ACS": self.daily_ranges, "3× weekly M5 ACS": self.weekly_ranges}[self.trial.stop]
                distance = 3 * ranges.get(stamp, np.nan)
            if not np.isfinite(distance) or distance <= 0:
                return None
            changes.update(sl_mode="volatility_scaled", stop_distance=distance)
        return replace(signal, **changes)


class ResearchData:
    def __init__(self, result_id):
        saved = saved_run(result_id)
        self.source = saved["config"]
        self.overview = saved["overview"]
        self.candles = candles_for_run(saved, SYMBOL)
        self.training = self.candles.loc[self.candles["time"] < CHECK_START]
        self.config = simulation_config(saved, SYMBOL)
        timeframe = self.source["timeframe"]
        touch = _prepare_strategy(self.candles, self.source, SYMBOL, {})
        close_back = _prepare_strategy(self.candles, {**self.source, "variant": "close_back_inside"}, SYMBOL, {})
        self.profiles = dict(zip(PROFILES, (touch, close_back, DirectionalReclaimReplay(close_back, self.candles, timeframe))))
        signals = {**touch.replay.signals, **close_back.replay.signals}
        self.volatility = volatility_at_signals(self.candles, timeframe, signals)
        self.facts = {
            "Touch": self._entry_facts(touch.replay.signals),
            "Close back inside": self._entry_facts(close_back.replay.signals),
        }
        self.facts["Directional reclaim"] = self.facts["Close back inside"]
        self.daily_ranges = daily_candle_ranges(self.candles, timeframe, 1)
        self.weekly_ranges = volatility_at_close(self.candles, timeframe)["trailing_7_days_m5"].to_dict()
        pip_size = get_instrument_spec(SYMBOL).pip_size
        self.fixed_stop = (50 + float(self.source["parameters"].get("gold_spread_buffer_pips", 2))) * pip_size

    def _entry_facts(self, signals, sessions=SESSIONS):
        candles = self.candles
        ranges = candles["high"] - candles["low"]
        bodies = (candles["close"] - candles["open"]).abs().div(ranges.where(ranges > 0)).fillna(0)
        timeframe = self.source["timeframe"]
        closed_at = candles["time"] + TIMEFRAME_LENGTHS[timeframe]
        facts = {}
        for stamp, body_fraction in zip(closed_at, bodies):
            signal = signals.get(stamp)
            if signal is None:
                continue
            zone, opening_minute = sessions[signal.session]
            local = stamp.tz_convert(zone)
            facts[stamp] = EntryFacts(
                session=signal.session, direction=signal.direction.value,
                weekday=WEEKDAYS[stamp.tz_convert(JOHANNESBURG).weekday()],
                minutes_after_open=local.hour * 60 + local.minute - opening_minute,
                volatility=self.volatility.get(stamp, "Unknown"), body_fraction=body_fraction,
                stop_acs=signal.stop_distance / signal.average_candle_size,
            )
        return facts


def init_worker(result_id):
    global research
    research = ResearchData(result_id)


def full_metrics(result):
    return {
        "trades": result.total_trades, "winRate": result.win_rate,
        "netReturnPercent": result.return_percent, "maxDrawdownPercent": result.max_drawdown_percent,
        "expectancyR": result.expectancy_r, "profitFactor": result.profit_factor,
    }


def entry_breakdown(trades, facts, check):
    groups = defaultdict(list)
    for trade in trades:
        if (trade.entry_time >= CHECK_START) != check or trade.entry_time < CHECK_START < trade.exit_time:
            continue
        entry = facts[trade.signal_time]
        for dimension, value in (
            ("session", entry.session), ("direction", entry.direction), ("weekday", entry.weekday),
            ("volatility", entry.volatility), ("first30minutes", entry.minutes_after_open < 30),
        ):
            groups[dimension, str(value)].append(trade)
    return [
        {
            "dimension": dimension, "condition": value, "trades": len(rows),
            "expectancyR": sum(trade.r_multiple for trade in rows) / len(rows),
            "netPnlUsd": sum(trade.pnl for trade in rows),
        }
        for (dimension, value), rows in sorted(groups.items())
    ]


def run_trial(trial, *, evaluation=False, higher_costs=False):
    data = research
    facts = data.facts[trial.profile]
    strategy = EntryAndExitReplay(data.profiles[trial.profile], trial, facts, data.daily_ranges, data.weekly_ranges, data.fixed_stop)
    config = higher_transaction_costs(data.config) if higher_costs else data.config
    simulator_type, options = BacktestSimulator, {}
    if trial.management == "Volatility target":
        simulator_type, options = RiskTargetReplay, {"volatility": data.volatility}
    elif trial.management == "Break-even at 80%":
        simulator_type = ProfitProtectionSimulator
        options = {"protection": Protection(trial.management, 0.8)}
    simulator = simulator_type(
        data.candles if evaluation else data.training, strategy, data.source["startingBalance"],
        min(data.source["riskPerTradePercent"], 1.0), symbol=SYMBOL, config=config, **options,
    )
    result = simulator.run()
    row = {"trial": asdict(trial), "costs": "50% higher" if higher_costs else "saved", "full": full_metrics(result)}
    if evaluation:
        row.update(_period_results(result, CHECK_START))
        if trial == Trial("Touch") and not higher_costs:
            if result.total_trades != data.overview["totalTrades"] or abs(result.return_percent - data.overview["netReturnPercent"]) > 0.02:
                raise ValueError("The original Gold replay differs from its saved result.")
        if trial in (Trial("Touch"), Trial("Directional reclaim")) and not higher_costs:
            row["entryBreakdown"] = {
                "train": entry_breakdown(result.trades, facts, False),
                "check": entry_breakdown(result.trades, facts, True),
            }
    else:
        split = _period_results(result, TRAIN_SPLIT)
        row.update(early=split["train"], year2025=split["check"])
    return row


def train_rank(row):
    early, recent = row["early"], row["year2025"]
    return (
        min(early["trades"], recent["trades"]) >= MIN_TRADES,
        min(early["expectancyR"], recent["expectancyR"]),
        row["full"]["expectancyR"],
        -row["full"]["maxDrawdownPercent"],
    )


def train_trials(pool, trials, cache, stage):
    new = [trial for trial in dict.fromkeys(trials) if trial not in cache]
    print(f"{stage}: {len(new)} pre-2026 replays", flush=True)
    for index, (trial, row) in enumerate(zip(new, pool.map(run_trial, new)), 1):
        cache[trial] = row
        if index % 10 == 0 or index == len(new):
            print(f"{stage}: {index}/{len(new)}", flush=True)
    return sorted((cache[trial] for trial in dict.fromkeys(trials)), key=train_rank, reverse=True)


def export_csv(path, report):
    columns = [
        "stage", "profile", "entry", "stop", "target_r", "management", "costs",
        "period", "trades", "netReturnPercent", "expectancyR", "profitFactor", "maxDrawdownPercent", "winRate",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        subsets = (
            ("training", report["training"], ("full", "early", "year2025")),
            ("full replay", report["evaluations"], ("full", "train", "check")),
            ("local sensitivity", report.get("sensitivity", []), ("full", "train", "check")),
        )
        for stage, rows, periods in subsets:
            for row in rows:
                for period in periods:
                    writer.writerow({
                        "stage": stage, **row["trial"], "costs": row["costs"], "period": period,
                        **{name: row[period][name] for name in columns if name in row[period]},
                    })


def local_sensitivity(pool, report):
    anchor = Trial("Directional reclaim", "30 minutes or later", "2× recent M5 ACS", 0.75)
    if asdict(anchor) not in report["bracketLeads"]:
        raise ValueError("The saved training shortlist does not contain the sensitivity reference.")
    variants = [
        replace(anchor, entry="25 minutes or later"),
        replace(anchor, entry="35 minutes or later"),
        replace(anchor, stop="1.75× recent M5 ACS"),
        replace(anchor, stop="2.25× recent M5 ACS"),
        replace(anchor, target_r=0.65),
        replace(anchor, target_r=0.85),
        replace(anchor, management="Break-even at 80%"),
    ]
    sensitivity = []
    for higher_costs in (False, True):
        for trial, row in zip(variants, pool.map(
            partial(run_trial, evaluation=True, higher_costs=higher_costs), variants,
        )):
            sensitivity.append(row)
            print(f"Local sensitivity ({row['costs']} costs): {trial}", flush=True)
    report["sensitivityReference"] = asdict(anchor)
    report["sensitivityMethod"] = (
        "Change one condition at a time around the 2× recent M5 range and 0.75R candidate. "
        "Use the same history and cost assumptions. This sensitivity check followed the initial 2026 comparison."
    )
    report["sensitivity"] = sensitivity


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--sensitivity", action="store_true")
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    if args.sensitivity:
        report = json.loads(args.output.read_text(encoding="utf-8"))
        if report["matrixId"] != matrix["jobId"] or report["sourceResultId"] != source["resultId"]:
            raise ValueError("The sensitivity report must use the original saved replay.")
        with ProcessPoolExecutor(max_workers=4, initializer=init_worker, initargs=(source["resultId"],)) as pool:
            local_sensitivity(pool, report)
        write_report(args.output, jsonable_encoder(report, custom_encoder={np.generic: lambda value: value.item()}))
        export_csv(args.output.with_suffix(".csv"), report)
        return

    cache = {}
    with ProcessPoolExecutor(max_workers=4, initializer=init_worker, initargs=(source["resultId"],)) as pool:
        entry_trials = [Trial(profile, condition) for profile in PROFILES for condition in ENTRY_CONDITIONS]
        entries = train_trials(pool, entry_trials, cache, "Entry screen")
        entry_leads = [Trial(**row["trial"]) for row in entries[:2]]
        contexts = list(dict.fromkeys([*entry_leads, Trial("Directional reclaim")]))
        bracket_trials = [
            replace(entry, stop=stop, target_r=target) for entry in contexts
            for stop in STOP_RULES for target in TARGETS
        ]
        brackets = train_trials(pool, bracket_trials, cache, "Stop and target screen")
        bracket_leads = [Trial(**row["trial"]) for row in brackets[:3]]
        lead = bracket_leads[0]
        management_trials = [
            lead, replace(lead, management="Break-even at 80%"), replace(lead, target_r=1, management="Volatility target"),
        ]
        management = train_trials(pool, management_trials, cache, "Management screen")
        selected = Trial(**management[0]["trial"])
        final_trials = list(dict.fromkeys([*(Trial(profile) for profile in PROFILES), *entry_leads, *bracket_leads, *management_trials]))
        evaluations = []
        for higher_costs in (False, True):
            for trial, row in zip(final_trials, pool.map(
                partial(run_trial, evaluation=True, higher_costs=higher_costs), final_trials,
            )):
                evaluations.append(row)
                print(f"Full replay ({row['costs']} costs): {trial}", flush=True)
    report = {
        "label": "Prototype - unverified", "strategy": STRATEGY, "pair": SYMBOL, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "trainSplit": TRAIN_SPLIT.isoformat(), "checkStart": CHECK_START.isoformat(),
        "minimumTradesPerTrainingHalf": MIN_TRADES, "selection": asdict(selected),
        "method": (
            "Rank on the weaker expectancy of two pre-2026 periods, preferring rows with at least "
            "30 trades per period. First screen entry conditions, then compare stops and targets on "
            "the top two entry rows and the unfiltered directional reclaim. Test management on the "
            "top training bracket. Evaluate the preselected settings on the previously reviewed 2026 "
            "sample and rerun with 50% higher spread, slippage and commission. M5 signals and "
            "features use completed candles. Scope is historical research."
        ),
        "training": list(cache.values()), "entryLeads": [asdict(trial) for trial in entry_leads],
        "bracketLeads": [asdict(trial) for trial in bracket_leads], "evaluations": evaluations,
    }
    write_report(args.output, jsonable_encoder(report, custom_encoder={np.generic: lambda value: value.item()}))
    export_csv(args.output.with_suffix(".csv"), report)


if __name__ == "__main__":
    main()
