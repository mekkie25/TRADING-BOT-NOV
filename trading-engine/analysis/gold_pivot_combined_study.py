"""Replay Gold Pivot Break-and-Retest with range, calendar and volatility evidence."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
import json
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from fastapi.encoders import jsonable_encoder

from analysis.gold_asia_fade_study import AsiaTrial, calendar_year_returns
from analysis.gold_first_five_conditions import SYMBOL, full_metrics
from analysis.gold_first_five_trade_review import Rule, group_stats
from analysis.gold_orb_study import REFERENCE, simulate
from analysis.gold_pivot_consolidation_study import DEFAULT, detect_case, phase_at, pivot_crossing, prepare_detection, write_signals
from analysis.gold_pivot_context_study import BAR, prior_period_levels
from analysis.gold_pivot_retest_study import PROFILES, PivotData, PivotReplay, prepare_profile
from analysis.two_gs_exit_study import CHECK_START, candles_for_run, saved_run
from analysis.two_gs_profit_protection_study import write_report
from engine.models import Direction
from research.ai_research import _period_results


TRAIN_CUT = datetime(2025, 1, 1, tzinfo=timezone.utc)
JOHANNESBURG = ZoneInfo("Africa/Johannesburg")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
VOLATILITY = ("Low", "Normal", "High", "Extreme")


@dataclass(frozen=True)
class EntryRule:
    month_end: int = 20
    omit_weekdays: tuple[str, ...] = ()
    entry_minutes: tuple[int, int] = (0, 90)
    volatility: tuple[str, ...] = ()
    range_stage: str = "any"
    advancing: bool = False
    weekly_path_clear: bool = False
    volatility_target: bool = False
    losing_exit_minutes: int | None = None


REFERENCE_ENTRY = EntryRule()
STAGES = {"any": 0, "breakout": 1, "retested": 2, "confirmed": 3}
R_BY_VOLATILITY = {"Low": 1.0, "Normal": 1.0, "High": 2.0, "Extreme": 3.0}


def entry_matches(rule, features):
    return (
        features["monthDay"] <= rule.month_end
        and features["weekday"] not in rule.omit_weekdays
        and rule.entry_minutes[0] < features["londonMinute"] <= rule.entry_minutes[1]
        and (not rule.volatility or features["volatility"] in rule.volatility)
        and STAGES[features["rangeStage"]] >= STAGES[rule.range_stage]
        and (not rule.advancing or features["advancingClose"])
        and (not rule.weekly_path_clear or features["weeklyPathClear"] is True)
    )


def observe_ranges(candles, native):
    positions = dict(zip(candles["time"] + BAR, candles.index))
    data = {}
    for stamp, signal in native.replay.signals.items():
        index = positions[stamp]
        data["pivot", stamp] = (
            index, pivot_crossing(candles, index, signal, int(native.parameters.get("hold_candles", 1)),
                                  int(native.parameters.get("pivot_retest_bars", 12))), signal.close_exit_level,
            "bullish" if signal.direction == Direction.BUY else "bearish",
        )
    prepare_detection(candles, data)
    return detect_case(("Trimmed wicks, all shapes", DEFAULT))[1]


def decision_features(data, anchor, signals, patterns):
    candles = data.candles
    profile = anchor.profile
    stop_multiple, _, stop_basis = anchor.stop.partition("× ")
    positions = dict(zip(candles["time"] + BAR, candles.index))
    broker_day = (candles["time"].dt.tz_convert("America/New_York").dt.tz_localize(None) + pd.Timedelta(hours=7)).dt.normalize()
    weekly = prior_period_levels(candles, broker_day.dt.to_period("W"), "H4")
    features = {}
    for stamp, signal in signals.items():
        facts = data.facts[profile][stamp]
        context = data.evidence[profile][stamp]
        if context["pivotKey"] not in ("R1", "S1"):
            continue
        source = patterns["pivot", stamp]
        observed = [(pattern, phase_at(pattern, stamp)) for pattern in source]
        known = [(pattern, phase) for pattern, phase in observed if phase is not None]
        stage = max((phase for _, phase in known), key=STAGES.get, default="any")
        idx = positions[stamp]
        side = 1 if signal.direction == Direction.BUY else -1
        distance = float(stop_multiple) * anchor.target_r * data.ranges[stop_basis][stamp]
        close = candles["close"].iat[idx]
        pivots = weekly.iloc[idx].dropna()
        gaps = side * (pivots - close)
        weekly_clear = bool(not (gaps.gt(0) & gaps.lt(distance)).any()) if len(pivots) and distance > 0 else None
        features[stamp] = {
            "signalAt": stamp, "direction": facts.direction, "pivot": context["pivotKey"],
            "monthDay": stamp.astimezone(JOHANNESBURG).day, "weekday": facts.weekday,
            "londonMinute": facts.minutes_after_open, "volatility": facts.volatility,
            "advancingClose": bool(context["advanceAcs"] > 0), "weeklyPathClear": weekly_clear,
            "rangeStage": stage,
            "nearRetest": any(phase in ("retested", "confirmed") and pattern.retest_type == "near" for pattern, phase in known),
            "pauseKnown": any(pattern.pause_detected_at is not None and pattern.pause_detected_at <= stamp for pattern, _ in known),
        }
    return features


def time_block(minute):
    return "First 30" if minute <= 30 else "31–60" if minute <= 60 else "61–90"


def weekday_review(trades, features):
    groups = {day: [[], []] for day in WEEKDAYS}
    for trade in trades:
        if trade.exit_time >= CHECK_START:
            continue
        weekday = features[trade.signal_time]["weekday"]
        groups[weekday][int(trade.entry_time >= TRAIN_CUT)].append({"pnl": trade.pnl, "r": trade.r_multiple})
    return {day: [group_stats(period) for period in periods] for day, periods in groups.items()}


def consistently_weak_weekdays(review):
    eligible = [day for day, periods in review.items()
                if all(p["trades"] >= 4 and p["expectancyR"] < 0 for p in periods)
                and sum(p["trades"] for p in periods) >= 10]
    return tuple(sorted(eligible, key=lambda day: sum(p["expectancyR"] for p in review[day]))[:2])


def build_trials(weak_days):
    ref = REFERENCE_ENTRY
    combined = replace(ref, omit_weekdays=weak_days, entry_minutes=(30, 90), volatility=("High",), advancing=True)
    return {
        "Earlier shortlist": ref,
        "Restore days 21–end": replace(ref, month_end=31),
        **{f"Skip {day}": replace(ref, omit_weekdays=(day,)) for day in WEEKDAYS},
        "Skip Monday and Thursday": replace(ref, omit_weekdays=("Monday", "Thursday")),
        **({"Skip consistently weak weekdays": replace(ref, omit_weekdays=weak_days)} if weak_days else {}),
        "First 30 minutes only": replace(ref, entry_minutes=(0, 30)),
        "Skip first 30 minutes": replace(ref, entry_minutes=(30, 90)),
        "Minutes 31–60 only": replace(ref, entry_minutes=(30, 60)),
        "Minutes 61–90 only": replace(ref, entry_minutes=(60, 90)),
        "High volatility": replace(ref, volatility=("High",)),
        "High or Extreme volatility": replace(ref, volatility=("High", "Extreme")),
        "Exclude Low volatility": replace(ref, volatility=("Normal", "High", "Extreme")),
        "Exclude Extreme volatility": replace(ref, volatility=("Low", "Normal", "High")),
        "Advancing confirmation": replace(ref, advancing=True),
        "Weekly pivot path clear": replace(ref, weekly_path_clear=True),
        "Volatility target, protection retained": replace(ref, volatility_target=True),
        "Close at 45 minutes if flat or losing": replace(ref, losing_exit_minutes=45),
        **{f"Linked range {stage}": replace(ref, range_stage=stage) for stage in ("breakout", "retested", "confirmed")},
        "All improvements, range evidence optional": combined,
        "All improvements, linked breakout": replace(combined, range_stage="breakout"),
        "All improvements, linked retest": replace(combined, range_stage="retested"),
        "All improvements, linked confirmation": replace(combined, range_stage="confirmed"),
        "Range retest and High volatility": replace(ref, range_stage="retested", volatility=("High",)),
        "Range retest after first 30 minutes": replace(ref, range_stage="retested", entry_minutes=(30, 90)),
        "Range confirmation and advancing close": replace(ref, range_stage="confirmed", advancing=True),
        "Range retest, weekly path clear": replace(ref, range_stage="retested", weekly_path_clear=True),
        "Range retest with volatility target": replace(ref, range_stage="retested", volatility_target=True),
        **({"Range retest without weak weekdays": replace(ref, range_stage="retested", omit_weekdays=weak_days)} if weak_days else {}),
    }


@dataclass(frozen=True)
class CombinedTrial(AsiaTrial):
    conditions: EntryRule = REFERENCE_ENTRY


class CombinedReplay(PivotReplay):
    def on_bar(self, context):
        stamp = context.current_time
        facts = self.data.range_features.get(stamp)
        conditions = self.trial.conditions
        if facts is None or not entry_matches(conditions, facts):
            return None
        signal = super().on_bar(context)
        if signal is not None and conditions.volatility_target:
            return replace(signal, target_r_multiple=R_BY_VOLATILITY.get(facts["volatility"], 2.0))
        return signal


def prepare_worker(data, anchor):
    global research, shortlist
    research, shortlist = data, anchor


def run_case(task):
    name, conditions, stress = task
    trial = CombinedTrial(**asdict(shortlist), conditions=conditions)
    rule = Rule("Close at 45 minutes if flat or losing", conditions.losing_exit_minutes, losing_only=True) if conditions.losing_exit_minutes else REFERENCE
    result = simulate(research, trial, rule, full=True, stress=stress, replay_type=CombinedReplay)
    full = {**full_metrics(result), "wins": result.wins, "losses": result.losses,
            "netPnl": result.return_percent * research.source["startingBalance"] / 100}
    print(f"{name} / {'higher' if stress else 'saved'} costs: {result.total_trades} trades, {result.return_percent:+.2f}%", flush=True)
    return {
        "condition": name, "rules": asdict(conditions), "costs": "50% higher" if stress else "saved", "full": full,
        **_period_results(result, CHECK_START), "earlyBefore2025": _period_results(result, TRAIN_CUT)["train"],
        "annual": calendar_year_returns(result, research.source["startingBalance"]),
    }, {trade.signal_time: float(trade.pnl) for trade in result.trades}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prior_report", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    prior = json.loads(args.prior_report.read_text(encoding="utf-8"))
    anchor = AsiaTrial(**prior["selection"])
    saved = saved_run(prior["sourceResultId"])
    candles = candles_for_run(saved, SYMBOL)
    profile, native = prepare_profile((anchor.profile, PROFILES[anchor.profile]), candles=candles, source=saved["config"])
    data = PivotData(saved, candles, {profile: native})
    baseline = simulate(data, anchor, Rule("Omit Days 21–end", omit=("monthPart", "Days 21–end")), full=True, replay_type=PivotReplay)
    old = {row["costs"]: row["full"] for row in prior["replays"] if row["rule"]["name"] == "Omit Days 21–end"}
    if baseline.total_trades != old["saved"]["trades"] or abs(baseline.return_percent - old["saved"]["netReturnPercent"]) > 0.02:
        raise ValueError("The earlier Gold pivot shortlist did not reproduce.")
    print(f"Shortlist matched: {baseline.total_trades} trades, {baseline.return_percent:+.2f}%", flush=True)
    patterns = observe_ranges(candles, native)
    data.range_features = decision_features(data, anchor, native.replay.signals, patterns)
    review = weekday_review(baseline.trades, data.range_features)
    weak_days = consistently_weak_weekdays(review)
    print(f"Earlier-period weekday exclusions: {weak_days or 'none with enough evidence'}", flush=True)
    trials = build_trials(weak_days)
    tasks = [(name, condition, stress) for name, condition in trials.items() for stress in (False, True)]
    with ProcessPoolExecutor(max_workers=args.workers, initializer=prepare_worker, initargs=(data, anchor)) as pool:
        rows, fills = zip(*pool.map(run_case, tasks))
    for row in rows[:2]:
        reference = old[row["costs"]]
        if (row["full"]["trades"] != reference["trades"]
                or abs(row["full"]["netReturnPercent"] - reference["netReturnPercent"]) > 0.02):
            raise ValueError("The combined replay did not match the earlier shortlist at both costs.")
    original_trades = {trade.signal_time: {"pnl": trade.pnl, "r": trade.r_multiple} for trade in baseline.trades}
    cohorts = {}
    for field in ("weekday", "timeBlock", "volatility", "rangeStage", "pauseKnown", "nearRetest"):
        def value(stamp):
            facts = data.range_features[stamp]
            return time_block(facts["londonMinute"]) if field == "timeBlock" else str(facts[field])
        groups = {value(stamp) for stamp in original_trades}
        cohorts[field] = {key: group_stats([trade for stamp, trade in original_trades.items() if value(stamp) == key])
                          for key in sorted(groups)}
    write_report(args.output, jsonable_encoder({
        "label": "Prototype - unverified", "symbol": SYMBOL, "timeframe": "M5", "sourceResultId": prior["sourceResultId"],
        "firstCandle": candles["time"].iat[0], "lastCandle": candles["time"].iat[-1], "candles": len(candles),
        "shortlist": asdict(anchor), "detector": asdict(DEFAULT), "weakWeekdays": weak_days,
        "trainingWeekdayEvidence": review, "baselineCohorts": cohorts, "replays": rows,
    }, custom_encoder={np.generic: lambda value: value.item()}))
    evidence = [
        {**facts, "trial": name, "passed": entry_matches(conditions, facts), "netPnl": fills[index].get(stamp),
         "baselinePnl": original_trades.get(stamp, {}).get("pnl")}
        for index, (name, conditions, stress) in enumerate(tasks) if not stress
        for stamp, facts in data.range_features.items()
    ]
    write_signals(args.output.with_name(args.output.stem + "_signals.csv"), evidence)


if __name__ == "__main__":
    main()
