"""Review the shortlisted Gold setup and replay isolated calendar and time-exit rules."""

import argparse
import csv
import json
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

import numpy as np
from fastapi.encoders import jsonable_encoder

from analysis.gold_first_five_conditions import (
    JOHANNESBURG, SYMBOL, TRAIN_SPLIT, EntryAndExitReplay, ResearchData, Trial, full_metrics,
)
from analysis.two_gs_exit_study import CHECK_START, higher_transaction_costs
from analysis.two_gs_profit_protection_study import write_report
from analytics.backtest_analysis import _epoch_seconds
from broker.costs import calculate_round_trip_commission
from data.bar_store import load_m1
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from engine.simulator import BacktestSimulator
from research.ai_research import _period_results


REFERENCE = Trial("Directional reclaim", "30 minutes or later", "2× recent M5 ACS", 0.75)
CHECKPOINTS = (15, 30, 45, 60)
NEW_YORK = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Rule:
    name: str
    minutes: int | None = None
    losing_only: bool = False
    omit: tuple[str, str] | None = None
    omit_weekdays: tuple[str, ...] = ()


class TimedExitSimulator(BacktestSimulator):
    """Test an elapsed-time exit after normal stop and target checks."""

    def __init__(self, *args, minutes, losing_only=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.hold_limit = timedelta(minutes=minutes)
        self.losing_only = losing_only
        self.timer_checked = False

    def _open_position(self, *args, **kwargs):
        trade = super()._open_position(*args, **kwargs)
        if trade is not None:
            self.timer_checked = False
        return trade

    def _close_if_due(self, trade, price, stamp):
        self.timer_checked = True
        if not self.losing_only or trade.pnl + self._unrealized_pnl(price, stamp) <= 0:
            self._close_position(trade, price, stamp, "time_exit")

    def _process_exits(self, trade, candle):
        if self.timer_checked:
            super()._process_exits(trade, candle)
            return
        deadline = trade.entry_time + self.hold_limit
        opened = candle.time.to_pydatetime()
        if opened >= deadline:
            # If history skipped the deadline, process any bracket crossed at the
            # first observed open, then use that open before later candle prices.
            event = self._exit_for_bar(trade, candle)
            if event is not None and event[2] == opened:
                super()._process_exits(trade, candle)
                return
            self._close_if_due(trade, float(candle.open), opened)
            if self.open_trade is not trade:
                return
        super()._process_exits(trade, candle)
        closed = opened + TIMEFRAME_LENGTHS[self.timeframe]
        if self.open_trade is trade and not self.timer_checked and closed >= deadline:
            self._close_if_due(trade, float(candle.close), closed)


def calendar_groups(stamp, facts):
    local = stamp.astimezone(JOHANNESBURG)
    return {
        "weekday": local.strftime("%A"),
        "monthPart": "Days 1–10" if local.day <= 10 else "Days 11–20" if local.day <= 20 else "Days 21–end",
        "volatility": facts.volatility,
        "session": facts.session,
    }


class CalendarReplay(EntryAndExitReplay):
    def __init__(self, *args, omit=None, omit_weekdays=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.omit = omit
        self.omit_weekdays = omit_weekdays

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None or (self.omit is None and not self.omit_weekdays):
            return signal
        groups = calendar_groups(context.current_time, self.facts[context.current_time])
        if groups["weekday"] in self.omit_weekdays:
            return None
        if self.omit is not None:
            dimension, value = self.omit
            if groups[dimension] == value:
                return None
        return signal


def simulate(data, rule, higher_costs=False):
    config = higher_transaction_costs(data.config) if higher_costs else data.config
    strategy = CalendarReplay(
        data.profiles[REFERENCE.profile], REFERENCE, data.facts[REFERENCE.profile],
        data.daily_ranges, data.weekly_ranges, data.fixed_stop,
        omit=rule.omit, omit_weekdays=rule.omit_weekdays,
    )
    simulator_type, options = BacktestSimulator, {}
    if rule.minutes is not None:
        simulator_type = TimedExitSimulator
        options = {"minutes": rule.minutes, "losing_only": rule.losing_only}
    simulator = simulator_type(
        data.candles, strategy, data.source["startingBalance"], min(data.source["riskPerTradePercent"], 1.0),
        symbol=SYMBOL, config=config, **options,
    )
    return simulator.run()


def init_worker(result_id):
    global research
    research = ResearchData(result_id)


def run_rule(rule, *, higher_costs=False):
    result = simulate(research, rule, higher_costs)
    return {
        "rule": asdict(rule), "costs": "50% higher" if higher_costs else "saved",
        "full": full_metrics(result), **_period_results(result, CHECK_START),
        "timedExits": sum(trade.exit_reason == "time_exit" for trade in result.trades),
    }


def liquidation_r(trade, mid, config, stamp=None):
    side = 1 if trade.direction == Direction.BUY else -1
    fills = [fill for fill in trade.exit_fills if stamp is not None and fill.time <= stamp and fill.time < trade.exit_time]
    lots = max(0.0, round(trade.size_lots - sum(fill.size_lots for fill in fills), 8))
    realized = sum(fill.pnl for fill in fills)
    value = config.pip_value_per_lot * lots / config.pip_size
    cost = (config.spread_pips + 2 * config.slippage_pips) * config.pip_size * value
    commission = calculate_round_trip_commission(lots, config.commission_per_lot_per_side)
    return (realized + side * (mid - trade.entry_mid_price) * value - cost - commission) / trade.risk_cash


def minute_path(trade, times, candles, config):
    entry = int(trade.entry_time.timestamp())
    exit_stamp = int(trade.exit_time.timestamp())
    first, last = map(int, np.searchsorted(times, [entry, exit_stamp]))
    confirmed_end = exit_stamp
    trigger_found = True
    if trade.exit_reason.startswith(("stop_loss", "take_profit", "runner", "break_even_stop")) and not trade.exit_reason.endswith("_gap"):
        final_bar_start = max(entry, exit_stamp - 300)
        final_bar = int(np.searchsorted(times, final_bar_start))
        half_spread = config.spread_pips * config.pip_size / 2
        side = 1 if trade.direction == Direction.BUY else -1
        adverse_column, favorable_column = ("low", "high") if side == 1 else ("high", "low")
        trigger_found = False
        confirmed_end = final_bar_start
        for index in range(final_bar, last):
            adverse = side * float(candles[adverse_column].iat[index]) - half_spread
            favorable = side * float(candles[favorable_column].iat[index]) - half_spread
            if trade.exit_reason == "break_even_stop":
                stop = trade.entry_price
            else:
                stop = trade.sl_price
            if adverse <= side * stop or (trade.tp_price is not None and favorable >= side * trade.tp_price):
                confirmed_end = int(times[index])
                trigger_found = True
                break
        last = int(np.searchsorted(times, confirmed_end))
    expected = max(0, (confirmed_end - entry) // 60)
    observed = 0
    first_close = first_adverse = None
    peak = None
    side = 1 if trade.direction == Direction.BUY else -1
    favorable_column = "high" if side == 1 else "low"
    for index in range(first, last):
        if times[index] != entry + observed * 60:
            break
        observed += 1
        opened = trade.entry_time + timedelta(minutes=observed - 1)
        if first_close is None:
            close = float(candles["close"].iat[index])
            first_close = liquidation_r(trade, close, config, opened + timedelta(minutes=1))
            first_adverse = side * (close - trade.entry_mid_price) < 0
        extreme = float(candles[favorable_column].iat[index])
        move = liquidation_r(trade, extreme, config, opened)
        peak = move if peak is None else max(peak, move)
    return {
        "minutesObserved": observed, "pathComplete": trigger_found and observed == expected,
        "firstCloseR": first_close, "firstCloseAdverse": first_adverse,
        "peakLiquidationR": peak, "everNetGreen": None if peak is None else peak > 0,
    }


def group_stats(rows):
    if not rows:
        return {"trades": 0, "wins": 0, "losses": 0, "expectancyR": None}
    return {
        "trades": len(rows), "wins": sum(row["pnl"] > 0 for row in rows),
        "losses": sum(row["pnl"] < 0 for row in rows),
        "expectancyR": sum(row["r"] for row in rows) / len(rows),
    }


def trade_rows(result, data, news, profile=REFERENCE.profile):
    candles = load_m1(SYMBOL)
    times = _epoch_seconds(candles["time"])
    closes = dict(zip(data.candles["time"] + TIMEFRAME_LENGTHS["M5"], data.candles["close"]))
    by_day = defaultdict(list)
    for event in news["events"]:
        when = datetime.fromisoformat(f'{event["date"]}T{event["timeEastern"]}').replace(tzinfo=NEW_YORK)
        by_day[when.date()].append((event["event"], when))
    facts = data.facts[profile]
    rows = []
    for trade in result.trades:
        marks = {}
        for minutes in CHECKPOINTS:
            checkpoint = trade.entry_time + timedelta(minutes=minutes)
            close = closes.get(checkpoint)
            if checkpoint < trade.exit_time and close is not None:
                marks[str(minutes)] = liquidation_r(trade, close, data.config, checkpoint)
        events = by_day[trade.entry_time.astimezone(NEW_YORK).date()]
        rows.append({
            "tradeId": trade.id, "entry": trade.entry_time.isoformat(), "exit": trade.exit_time.isoformat(),
            "period": "2026" if trade.entry_time >= CHECK_START else "2025" if trade.entry_time >= TRAIN_SPLIT else "before 2025",
            "direction": trade.direction.value, **calendar_groups(trade.signal_time, facts[trade.signal_time]),
            "durationMinutes": (trade.exit_time - trade.entry_time).total_seconds() / 60,
            "pnl": trade.pnl, "r": trade.r_multiple, "exitReason": trade.exit_reason,
            "checkpointR": marks, **minute_path(trade, times, candles, data.config),
            "trackedReleasesOnEntryDate": [event for event, _ in events],
            "trackedReleasesWithin30MinutesOfEntry": [
                event for event, when in events if abs(when - trade.entry_time) <= timedelta(minutes=30)
            ],
            "trackedReleasesDuringTrade": [
                event for event, when in events if trade.entry_time <= when <= trade.exit_time
            ],
        })
    return rows


def summarize_rows(rows):
    groups = {}
    for field in ("weekday", "monthPart", "volatility", "session", "direction"):
        groups[field] = []
        for value in sorted({row[field] for row in rows}):
            matching = [row for row in rows if row[field] == value]
            groups[field].append({
                "condition": value, **group_stats(matching),
                **{period: group_stats([row for row in matching if row["period"] == period])
                   for period in ("before 2025", "2025", "2026")},
            })
    durations = []
    for label, lower, upper in (("0–5m", -1, 5), (">5–15m", 5, 15), (">15–30m", 15, 30),
                                (">30–60m", 30, 60), (">60m", 60, float("inf"))):
        durations.append({
            "duration": label, **group_stats([row for row in rows if lower < row["durationMinutes"] <= upper]),
        })
    checkpoints = {}
    for minute in map(str, CHECKPOINTS):
        matching = [row for row in rows if minute in row["checkpointR"]]
        checkpoints[minute] = {
            **group_stats(matching), "netGreen": group_stats([row for row in matching if row["checkpointR"][minute] > 0]),
            "notNetGreen": group_stats([row for row in matching if row["checkpointR"][minute] <= 0]),
        }
    losses = [row for row in rows if row["pnl"] < 0]
    wins = [row for row in rows if row["pnl"] > 0]
    paths = [row for row in losses if row["pathComplete"] and row["minutesObserved"] > 0]
    return {
        "groups": groups, "durations": durations, "checkpoints": checkpoints,
        "winnerMedianMinutes": median(row["durationMinutes"] for row in wins) if wins else None,
        "loserMedianMinutes": median(row["durationMinutes"] for row in losses) if losses else None,
        "loserPaths": {
            "losers": len(losses), "measurable": len(paths),
            "firstCloseAdverse": sum(row["firstCloseAdverse"] for row in paths),
            "firstCloseNetNegative": sum(row["firstCloseR"] < 0 for row in paths),
            "everNetGreen": sum(row["everNetGreen"] for row in paths),
        },
        "news": {
            field: {"matched": group_stats([row for row in rows if row[field]]),
                    "unmatched": group_stats([row for row in rows if not row[field]])}
            for field in ("trackedReleasesOnEntryDate", "trackedReleasesWithin30MinutesOfEntry", "trackedReleasesDuringTrade")
        },
    }


def calendar_trials(groups):
    candidates = []
    for field in ("weekday", "monthPart", "volatility"):
        eligible = [
            group for group in groups[field]
            if all(group[period]["trades"] >= 5 and group[period]["expectancyR"] < 0 for period in ("before 2025", "2025"))
            and sum(group[period]["trades"] for period in ("before 2025", "2025")) >= 12
        ]
        if eligible:
            excluded = min(eligible, key=lambda group: sum(group[period]["expectancyR"] for period in ("before 2025", "2025")))
            candidates.append(Rule(f'Omit {excluded["condition"]}', omit=(field, excluded["condition"])))
    return candidates


def weekday_trials():
    return [
        Rule(f"{exit_name} · {entry_name}", minutes, omit_weekdays=omitted)
        for exit_name, minutes in (("No time cap", None), ("60-minute cap", 60))
        for entry_name, omitted in (
            ("all weekdays", ()),
            ("skip Monday", ("Monday",)),
            ("skip Thursday", ("Thursday",)),
            ("skip Monday and Thursday", ("Monday", "Thursday")),
        )
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("conditions_report", type=Path)
    parser.add_argument("news", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--weekday-study", action="store_true", help="Compare Monday and Thursday exclusions.")
    args = parser.parse_args()
    source = json.loads(args.conditions_report.read_text(encoding="utf-8"))
    news = json.loads(args.news.read_text(encoding="utf-8"))
    result_id = source["sourceResultId"]
    data = ResearchData(result_id)
    baseline = Rule("Reference")
    base = simulate(data, baseline)
    previous = next(r for r in source["evaluations"] if r["trial"] == asdict(REFERENCE) and r["costs"] == "saved")
    if base.total_trades != previous["full"]["trades"] or abs(base.return_percent - previous["full"]["netReturnPercent"]) > 1e-8:
        raise ValueError("The trade-review replay does not reproduce the shortlisted setup.")
    rows = trade_rows(base, data, news)
    summary = summarize_rows(rows)
    del base, data
    rules = weekday_trials() if args.weekday_study else [
        baseline, *(Rule(f"{minutes}-minute cap", minutes) for minutes in CHECKPOINTS),
        Rule("Close at 30 minutes if net P&L is zero or negative", 30, True),
        *calendar_trials(summary["groups"]),
    ]
    print(f"Review of {len(rows)} trades. Replaying {len(rules)} isolated rules at two cost levels.", flush=True)
    results = []
    with ProcessPoolExecutor(max_workers=4, initializer=init_worker, initargs=(result_id,)) as pool:
        for higher_costs in (False, True):
            for row in pool.map(partial(run_rule, higher_costs=higher_costs), rules):
                results.append(row)
                print(f"{row['rule']['name']}: {row['costs']} costs", flush=True)
    report = {
        "label": "Prototype - unverified", "sourceResultId": result_id, "strategy": source["strategy"],
        "pair": SYMBOL, "reference": asdict(REFERENCE), "newsSources": news["archives"], "newsScope": news["scope"],
        "method": (
            "Describe the original 141 chronological trades. M1 excursions omit the minute that first "
            "touches the original bracket in the exit bar and stop at any M1 gap. Liquidation marks "
            "include both sides' modeled costs. At each checkpoint count only trades still open after "
            "that time. Reapply the strategy and risk sizing for each time-exit or one-factor calendar "
            "exclusion. Calendar exclusions, when eligible, require negative expectancy in both pre-2026 "
            "periods with at least five trades per period and twelve in total. Archived announcements "
            "label historical observations only."
        ),
        **summary, "trades": rows, "replays": results,
    }
    if args.weekday_study:
        report["method"] += (
            " The weekday study explicitly tests Monday and Thursday singly and together "
            "at the Johannesburg signal date. Each comparison uses its own all-weekdays exit baseline. "
            "Weekdays were chosen after reviewing this history, so the 2026 slice is a diagnostic, "
            "and independent confirmation requires fresh data."
        )
    write_report(args.output, jsonable_encoder(report, custom_encoder={np.generic: lambda value: value.item()}))
    with args.output.with_name(args.output.stem + "_trades.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows({
            key: json.dumps(value) if isinstance(value, (dict, list)) else value
            for key, value in row.items()
        } for row in rows)


if __name__ == "__main__":
    main()
