"""Audit Gold Grids losses and compare chronological daily trade selection policies."""

import argparse
import csv
import json
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, replace
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi.encoders import jsonable_encoder

from analysis.gold_asia_fade_study import calendar_year_returns
from analysis.gold_first_five_conditions import JOHANNESBURG, SYMBOL, full_metrics
from analysis.gold_first_five_trade_review import TimedExitSimulator, group_stats
from analysis.gold_grids_study import BASELINE, LATE_ENTRY, PROFILES, STRATEGY, GridWinData, GridWinReplay, prepare_profile
from analysis.gold_orb_study import REFERENCE
from analysis.two_gs_exit_study import CHECK_START, candles_for_run, higher_transaction_costs, saved_run
from analysis.two_gs_profit_protection_study import write_report
from analytics.backtest_analysis import _market_structure
from data.timeframes import TIMEFRAME_LENGTHS
from engine.simulator import BacktestSimulator
from research.ai_research import _period_results
from strategies.the_flip import _confirmed_swings


CANDIDATE = replace(BASELINE, entry=f"Confirmation close advances toward target + {LATE_ENTRY} + New York", target_r=3.0)
NEW_YORK = ZoneInfo("America/New_York")
TRAIN_PERIODS = ("before 2025", "2025")
PERIODS = (*TRAIN_PERIODS, "2026")


def grid_level_kind(price):
    level = round(price) % 100
    if level == 0:
        return "Whole hundred"
    if level == 50:
        return "Half hundred"
    if level in (25, 75):
        return "Quarter hundred"
    return "Other $10 line" if level % 10 == 0 else "Other $5 line"


def next_clock_cutoff(entry, zone, hour):
    local = entry.astimezone(zone)
    cutoff = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    return cutoff if cutoff > local else cutoff + timedelta(days=1)


class ClockExit(TimedExitSimulator):
    def __init__(self, *args, clock, **kwargs):
        super().__init__(*args, minutes=0, **kwargs)
        self.clock = clock

    def _open_position(self, *args, **kwargs):
        trade = super()._open_position(*args, **kwargs)
        if trade is not None:
            zone, hour = self.clock
            cutoff = next_clock_cutoff(trade.entry_time, zone, hour)
            self.hold_limit = cutoff.astimezone(trade.entry_time.tzinfo) - trade.entry_time
        return trade


FILTERS = {
    "After first hour": ("time", lambda row: row["minutesAfterOpen"] > 60),
    "Minute 35–60": ("time", lambda row: row["minutesAfterOpen"] <= 60),
    "High volatility only": ("volatility", lambda row: row["volatility"] == "High"),
    "Extreme volatility only": ("volatility", lambda row: row["volatility"] == "Extreme"),
    "Skip Extreme volatility": ("volatility", lambda row: row["volatility"] != "Extreme"),
    "Low or Normal volatility": ("volatility", lambda row: row["volatility"] in ("Low", "Normal")),
    "Whole or half hundred": ("level", lambda row: row["levelKind"] in ("Whole hundred", "Half hundred")),
    "Quarter hundreds only": ("level", lambda row: row["levelKind"] == "Quarter hundred"),
    "Other $5 and $10 lines": ("level", lambda row: row["levelKind"].startswith("Other")),
    "Other $10 lines only": ("level", lambda row: row["levelKind"] == "Other $10 line"),
    "Other $5 lines only": ("level", lambda row: row["levelKind"] == "Other $5 line"),
    "Confirmed break before signal": ("structure", lambda row: row["priorBreak"]),
    "Confirmed break by signal close": ("structure", lambda row: row["priorBreak"] or row["confirmBreak"]),
    "No confirmed break by signal close": ("structure", lambda row: not (row["priorBreak"] or row["confirmBreak"])),
    "Ranging market": ("consolidation", lambda row: row["market"] == "Ranging"),
    "Trending or breakout market": ("consolidation", lambda row: row["market"] in ("Trending", "Breakout")),
    "Consolidating last hour": ("consolidation", lambda row: row["hourEfficiency"] <= 0.30),
    "Directional last hour": ("consolidation", lambda row: row["hourEfficiency"] > 0.30),
    **{
        f"Skip days {start}–{end}": ("week", lambda row, week=week: row["monthWeek"] != week)
        for week, (start, end) in enumerate(((1, 7), (8, 14), (15, 21), (22, 28), (29, 31)), 1)
    },
}


@dataclass(frozen=True)
class Case:
    name: str
    condition: str | None = None
    min_score: int = 0
    cap: int | None = None
    clock: str | None = None


CONTROL = Case("A++ baseline")


def directional_breaks(close, swing):
    reference = swing.shift(1)
    above = close.gt(reference) & close.shift(1).le(reference)
    below = close.lt(reference) & close.shift(1).ge(reference)
    return above, below


class SelectionData(GridWinData):
    def __init__(self, saved, candles, profiles):
        super().__init__(saved, candles, profiles)
        frame = candles[["time", "high", "low", "close"]].copy()
        frame["closed_at"] = frame["time"] + TIMEFRAME_LENGTHS["M5"]
        _confirmed_swings(frame, "M5", {})
        close = frame["close"]
        highs, _ = directional_breaks(close, frame["swing_high"])
        _, lows = directional_breaks(close, frame["swing_low"])
        breaks = {"BUY": highs.to_numpy(), "SELL": lows.to_numpy()}
        prior = {
            "BUY": highs.shift(1, fill_value=False).rolling(6, min_periods=1).sum().gt(0).to_numpy(),
            "SELL": lows.shift(1, fill_value=False).rolling(6, min_periods=1).sum().gt(0).to_numpy(),
        }
        changes = close.diff().abs().rolling(12).sum()
        efficiency = close.diff(12).abs().div(changes.where(changes > 0)).fillna(0).to_numpy()
        ranges = frame["high"] - frame["low"]
        acs = ranges.rolling(20).mean().to_numpy()
        close, ranges = close.to_numpy(), ranges.to_numpy()
        positions = dict(zip(frame["closed_at"], range(len(frame))))
        self.context = {}
        for stamp, facts in self.win_facts.items():
            index = positions[stamp]
            side = facts["direction"]
            local = stamp.astimezone(JOHANNESBURG)
            level = self.geometry[BASELINE.profile][stamp]["line"]
            self.context[stamp] = {
                **facts, "level": level, "levelKind": grid_level_kind(level), "monthWeek": (local.day - 1) // 7 + 1,
                "sastHour": local.hour, "confirmBreak": bool(breaks[side][index]), "priorBreak": bool(prior[side][index]),
                "market": _market_structure(close, ranges, acs, index), "hourEfficiency": float(efficiency[index]),
            }
        self.checks = ()


class SelectionReplay(GridWinReplay):
    def __init__(self, data, case):
        super().__init__(data, CANDIDATE, REFERENCE)
        self.case = case

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None:
            return None
        facts = self.data.context[context.current_time]
        if self.case.condition is not None and not FILTERS[self.case.condition][1](facts):
            return None
        score = sum(FILTERS[name][1](facts) for name in self.data.checks)
        return signal if score >= self.case.min_score else None


def simulate_case(data, case, stress=False):
    config = higher_transaction_costs(data.config) if stress else data.config
    config = replace(config, max_daily_trades=case.cap)
    clocks = {"01:00 SAST": (JOHANNESBURG, 1), "16:00 New York": (NEW_YORK, 16)}
    simulator = ClockExit if case.clock else BacktestSimulator
    options = {"clock": clocks[case.clock]} if case.clock else {}
    return simulator(
        data.candles, SelectionReplay(data, case), data.source["startingBalance"], data.source["riskPerTradePercent"],
        symbol=SYMBOL, config=config, **options,
    ).run()


def period_label(stamp):
    if stamp >= CHECK_START:
        return "2026"
    return "2025" if stamp.year == 2025 else "before 2025"


def in_new_york_entry_window(stamp):
    local = stamp.astimezone(NEW_YORK)
    return 605 <= local.hour * 60 + local.minute <= 660


def evidence_rows(result, data):
    return [
        {
            **data.context[trade.signal_time], "signalAt": trade.signal_time, "entryAt": trade.entry_time,
            "exitAt": trade.exit_time, "period": period_label(trade.entry_time),
            "r": trade.r_multiple, "pnl": trade.pnl, "exitReason": trade.exit_reason,
            "heldAtOneSast": trade.exit_time > next_clock_cutoff(trade.entry_time, JOHANNESBURG, 1),
            "heldAfterNewYorkClose": trade.exit_time > next_clock_cutoff(trade.entry_time, NEW_YORK, 16),
        }
        for trade in result.trades
    ]


def compare_conditions(rows):
    comparisons = []
    for name, (family, matches) in FILTERS.items():
        periods = {}
        for period in ("full", *PERIODS):
            selected = [row for row in rows if period == "full" or row["period"] == period]
            periods[period] = {
                "kept": group_stats([row for row in selected if matches(row)]),
                "omitted": group_stats([row for row in selected if not matches(row)]),
            }
        slices = [periods[period] for period in TRAIN_PERIODS]
        supported = all(min(part["kept"]["trades"], part["omitted"]["trades"]) >= 10 for part in slices)
        edge = min(part["kept"]["expectancyR"] - part["omitted"]["expectancyR"] for part in slices) if supported else None
        comparisons.append({"condition": name, "family": family, "trainingEdge": edge, **periods})
    return comparisons


def score_checks(comparisons):
    leads = sorted(
        (row for row in comparisons if row["trainingEdge"] is not None and row["trainingEdge"] > 0),
        key=lambda row: row["trainingEdge"], reverse=True,
    )
    by_family = {}
    for row in leads:
        by_family.setdefault(row["family"], row["condition"])
    return tuple(by_family.values())[:3]


def init_worker(data):
    global research
    research = data


def replay(task):
    case, stress = task
    result = simulate_case(research, case, stress)
    daily = Counter(trade.entry_time.date() for trade in result.trades)
    return {
        "case": asdict(case), "costs": "50% higher" if stress else "saved",
        "full": {**full_metrics(result), "wins": result.wins, "losses": result.losses, "netProfit": result.net_profit},
        **_period_results(result, CHECK_START),
        "annual": calendar_year_returns(result, research.source["startingBalance"]),
        "entriesPerSignalDay": dict(Counter(daily.values())),
        "timedExits": sum(trade.exit_reason == "time_exit" for trade in result.trades),
    }


def write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(jsonable_encoder(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    saved = saved_run(source["resultId"])
    candles = candles_for_run(saved, SYMBOL)
    name, profile = prepare_profile((BASELINE.profile, PROFILES[BASELINE.profile]), candles=candles, source=saved["config"])
    data = SelectionData(saved, candles, {name: profile})
    baseline = simulate_case(data, CONTROL)
    if (baseline.total_trades, baseline.wins, baseline.losses) != (257, 75, 182):
        raise ValueError("The late New York A++ reference did not reproduce the saved trade counts.")
    rows = evidence_rows(baseline, data)
    comparisons = compare_conditions(rows)
    data.checks = score_checks(comparisons)
    print(f"Training-only score checks: {data.checks}", flush=True)

    cases = [
        CONTROL, *(Case(name, condition=name) for name in FILTERS),
        Case("Flat at 01:00 SAST", clock="01:00 SAST"), Case("Flat at 16:00 New York", clock="16:00 New York"),
        *(Case(f"First {cap} eligible per day", cap=cap) for cap in (1, 2, 4)),
    ]
    if data.checks:
        threshold = min(2, len(data.checks))
        cases.extend([
            Case("Quality threshold", min_score=threshold),
            *(Case(f"Quality threshold, cap {cap}", min_score=threshold, cap=cap) for cap in (1, 2, 4)),
            Case("Require every quality check", min_score=len(data.checks)),
        ])
    jobs = [(case, stress) for case in cases for stress in (False, True)]
    print(f"Grid loss and selection study: {len(jobs)} full replays", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        results = []
        for row in pool.map(replay, jobs):
            results.append(row)
            if len(results) % 10 == 0 or len(results) == len(jobs):
                print(f"Grid loss and selection study: {len(results)}/{len(jobs)}", flush=True)

    observed = {row["signalAt"]: row for row in rows}
    skipped = {item["signal_time"]: item["reason"] for item in baseline.skipped_signals}
    signals = []
    for stamp, facts in data.context.items():
        if not (facts["advances"] and facts["minutesAfterOpen"] >= 35 and facts["session"] == "New York"):
            continue
        trade = observed.get(stamp)
        checks = [name for name in data.checks if FILTERS[name][1](facts)]
        signals.append({
            "signalAt": stamp, "strategy": STRATEGY, "pair": SYMBOL, "timeframe": "M5", **facts,
            "qualityScore": len(checks), "passingChecks": " | ".join(checks),
            "referenceStatus": "filled" if trade else skipped.get(stamp, "unfilled"),
            "referenceNetR": trade["r"] if trade else None, "referenceNetPnl": trade["pnl"] if trade else None,
        })
    for row in rows:
        row["qualityScore"] = sum(FILTERS[name][1](row) for name in data.checks)
    score_groups = [
        {"score": score, **{
            period: group_stats([row for row in rows if row["qualityScore"] == score and row["period"] == period])
            for period in PERIODS
        }} for score in range(len(data.checks) + 1)
    ]
    categories = {}
    for field in ("monthWeek", "volatility", "levelKind", "market", "priorBreak", "heldAtOneSast", "heldAfterNewYorkClose"):
        categories[field] = [
            {"condition": value, "full": group_stats([row for row in rows if row[field] == value]), **{
                period: group_stats([row for row in rows if row[field] == value and row["period"] == period])
                for period in PERIODS
            }} for value in sorted({row[field] for row in rows})
        ]

    report = {
        "label": "Prototype - unverified", "strategy": STRATEGY, "symbol": SYMBOL, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"], "candidate": asdict(CANDIDATE),
        "method": ("Compare losing and winning trades from the late New York A++ reference. Candidate features are known "
                   "at signal close. A structural break closes through a prior confirmed M15 swing, with two complete confirming "
                   "M15 candles. Prior break checks the previous six M5 closes. Last-hour consolidation uses close-to-close "
                   "efficiency at or below 0.30. Round levels are the $100 grid, halves $50 and quarters $25 or $75. "
                   "Quality uses the three best distinct pre-2026 condition families with an edge in both early periods, "
                   "and opens the first eligible setup that passes the threshold and the UTC daily cap."),
        "checks": data.checks, "trainingCutoff": CHECK_START, "scoreGroups": score_groups,
        "entryHoursSast": dict(Counter(row["entryAt"].astimezone(JOHANNESBURG).hour for row in rows)),
        "entriesOutsideNewYorkWindow": sum(not in_new_york_entry_window(row["entryAt"]) for row in rows),
        "categories": categories, "conditionDiagnostics": comparisons, "replays": results,
    }
    write_report(args.output, jsonable_encoder(report))
    write_csv(args.output.with_name(args.output.stem + "_trades.csv"), rows)
    write_csv(args.output.with_name(args.output.stem + "_signals.csv"), signals)


if __name__ == "__main__":
    main()

