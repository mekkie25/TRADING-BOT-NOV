"""Compare Gold $5 Grids variants on the saved three-year M5 replay."""

import argparse
import json
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, replace
from functools import partial
from math import isclose
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

from analysis.gold_asia_fade_study import AsiaTrial, write_outputs
from analysis.gold_first_five_conditions import ENTRY_CONDITIONS, SESSIONS, SYMBOL, ResearchData
from analysis.gold_first_five_trade_review import (
    CHECKPOINTS, Rule, calendar_groups, calendar_trials, group_stats, summarize_rows, trade_rows,
)
from analysis.gold_orb_study import (
    REFERENCE, STOP_RULES as ORB_STOP_RULES, OrbReplay, calendar_rules, evaluate, replay_case, screen, simulate,
)
from analysis.two_gs_exit_followup import daily_candle_ranges, review_trades, volatility_at_signals
from analysis.two_gs_exit_study import CHECK_START, candles_for_run, saved_run, simulation_config, volatility_at_close
from analysis.two_gs_profit_protection_study import VARIANTS
from broker.instrument_specs import get_instrument_spec
from data.bar_store import load_m1
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from research.ai_research import _prepare_strategy


STRATEGY = "two_gs_grids"
BASELINE = AsiaTrial("Grid hold")
PROFILES = {
    BASELINE.profile: ("grid_hold", {}),
    "$5 stop and target": ("five_dollars_each_way", {}),
    "One-candle hold": ("grid_hold", {"hold_candles": 1}),
    "Three-candle hold": ("grid_hold", {"hold_candles": 3}),
}
FIXED_STOP = "Fixed $2.50"
STOP_RULES = (ORB_STOP_RULES[0], FIXED_STOP, *ORB_STOP_RULES[2:])
WIDE_PROFILES = {
    BASELINE.profile: PROFILES[BASELINE.profile],
    "$7.50 grid": ("grid_hold", {"grid_size": 7.5}),
    "$10 grid": ("grid_hold", {"grid_size": 10.0}),
}
LOSS_FILTERS = {
    "Entry within 15% of grid": ("stretch", 0.15),
    "Entry within 25% of grid": ("stretch", 0.25),
    "Entry within 35% of grid": ("stretch", 0.35),
    "Next grid offers at least 0.75R net": ("reward", 0.75),
    "Next grid offers at least 1R net": ("reward", 1.0),
    "Next grid offers at least 1.25R net": ("reward", 1.25),
    "Grid at least 2 recent candle ranges": ("spacing", 2.0),
    "Grid at least 3 recent candle ranges": ("spacing", 3.0),
}

FAST_WIN_MINUTES = 10
LATE_ENTRY = "35 minutes or later"
WIN_PERIODS = ("before 2025", "2025", "2026")
WIN_CONDITIONS = {
    "Session timing": {
        "First 30 minutes": lambda row: row["minutesAfterOpen"] <= 30,
        "Minutes 35–60": lambda row: 30 < row["minutesAfterOpen"] <= 60,
        "After minute 60": lambda row: row["minutesAfterOpen"] > 60,
    },
    "Session": {session: lambda row, session=session: row["session"] == session for session in SESSIONS},
    "Direction": {direction: lambda row, direction=direction: row["direction"] == direction for direction in ("BUY", "SELL")},
    "Weekday": {
        day: lambda row, day=day: row["weekday"] == day
        for day in ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")
    },
    "Month": {
        part: lambda row, part=part: row["monthPart"] == part
        for part in ("Days 1–10", "Days 11–20", "Days 21–end")
    },
    "Volatility": {
        regime: lambda row, regime=regime: row["volatility"] == regime
        for regime in ("Low", "Normal", "High", "Extreme")
    },
    "Distance from grid": {
        "Close within 35% of grid": lambda row: row["stretch"] <= 0.35,
        "Close 35–100% of grid away": lambda row: 0.35 < row["stretch"] < 1.0,
        "Close beyond next grid": lambda row: row["stretch"] >= 1.0,
    },
    "Target geometry": {
        "Target stays at next grid": lambda row: row["targetAtGrid"],
        "Target uses a fallback": lambda row: not row["targetAtGrid"],
    },
    "Rejection wick": {
        "Rejection wick at least 65%": lambda row: row["rejectionWick"] >= 0.65,
        "Rejection wick below 65%": lambda row: row["rejectionWick"] < 0.65,
    },
    "Confirmation candle": {
        "Confirmation body at least 50% in trade direction": lambda row: row["signedBody"] >= 0.5,
        "Confirmation close in favorable outer quarter": lambda row: row["closeLocation"] >= 0.75,
        "Confirmation body against trade": lambda row: row["signedBody"] < 0,
    },
    "Follow-through": {
        "Confirmation close advances toward target": lambda row: row["advances"],
        "Confirmation close does not advance": lambda row: not row["advances"],
    },
    "Candle range": {
        "Confirmation range at least recent M5 average": lambda row: row["relativeRange"] >= 1.0,
        "Confirmation range below recent M5 average": lambda row: row["relativeRange"] < 1.0,
    },
}
WIN_FILTERS = {name: predicate for group in WIN_CONDITIONS.values() for name, predicate in group.items()}
WIN_FILTERS[LATE_ENTRY] = lambda row: row["minutesAfterOpen"] >= 35


def prepare_profile(item, *, candles, source):
    name, (variant, parameters) = item
    setup = {**source, "variant": variant, "parameters": {**source["parameters"], **parameters}}
    strategy = _prepare_strategy(candles, setup, SYMBOL, {})
    print(f"{name}: {len(strategy.replay.signals)} eligible signals", flush=True)
    return name, strategy


class GridData(ResearchData):
    def __init__(self, saved, candles, profiles):
        self.source, self.overview = saved["config"], saved["overview"]
        self.candles = candles
        self.training = candles.loc[candles["time"] < CHECK_START]
        self.config = simulation_config(saved, SYMBOL)
        self.profiles = profiles
        signals = {name: strategy.replay.signals for name, strategy in profiles.items()}
        self.volatility = volatility_at_signals(candles, "M5", set().union(*signals.values()))
        self.facts = {name: self._entry_facts(profile_signals) for name, profile_signals in signals.items()}
        self.ranges = {
            "today": daily_candle_ranges(candles, "M5", 1),
            "today + previous trading date": daily_candle_ranges(candles, "M5", 2),
            "trailing 7 days": volatility_at_close(candles)["trailing_7_days_m5"].to_dict(),
        }
        self.fixed_stop = 2.50


class GridReplay(OrbReplay):
    fixed_stop_label = FIXED_STOP

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None or signal.sl_mode != "structural" or self.trial.stop_scale == 1.0:
            return signal
        distance = signal.stop_distance * self.trial.stop_scale
        side = 1 if signal.direction == Direction.BUY else -1
        return replace(
            signal, stop_distance=distance,
            structural_stop_price=signal.structural_stop_price - side * (distance - signal.stop_distance),
        )


def grid_geometry(signal, close, grid, stop_offset, round_trip_cost):
    """Measure the next actual grid line using the signal close and saved costs."""
    side = 1 if signal.direction == Direction.BUY else -1
    line = signal.structural_stop_price + side * stop_offset
    distance = side * (close - line)
    return {
        "line": line,
        "grid": grid,
        "stretch": distance / grid,
        "reward": (grid - distance - round_trip_cost) / (signal.stop_distance + round_trip_cost),
        "spacing": grid / signal.average_candle_size,
    }


class GridLossData(GridData):
    def __init__(self, saved, candles, profiles):
        super().__init__(saved, candles, profiles)
        closes = dict(zip(candles["time"] + TIMEFRAME_LENGTHS["M5"], candles["close"]))
        params = self.source["parameters"]
        spread_buffer = get_instrument_spec(SYMBOL).pip_size * float(params.get("gold_spread_buffer_pips", 2))
        cost = self.config
        costs = ((cost.spread_pips + 2 * cost.slippage_pips) * cost.pip_size
                 + 2 * cost.commission_per_lot_per_side * cost.pip_size / cost.pip_value_per_lot)
        self.geometry = {
            name: {
                stamp: grid_geometry(
                    signal, closes[stamp],
                    float(WIDE_PROFILES[name][1].get("grid_size", params.get("grid_size", 5.0))),
                    float(params.get("grid_stop_dollars", 2.5)) + spread_buffer
                    + float(params.get("structural_buffer_acs", 0.0)) * signal.average_candle_size,
                    costs,
                )
                for stamp, signal in strategy.replay.signals.items()
            }
            for name, strategy in profiles.items()
        }


class GridLossReplay(GridReplay):
    def __init__(self, data, trial, rule):
        self.geometry = data.geometry[trial.profile]
        self.filter = LOSS_FILTERS.get(trial.entry)
        super().__init__(data, replace(trial, entry="All entries") if self.filter else trial, rule)

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None or self.filter is None:
            return signal
        field, limit = self.filter
        value = self.geometry[context.current_time][field]
        allowed = value <= limit if field == "stretch" else value >= limit
        return signal if allowed else None


def confirmation_facts(signal, rejection, confirmation, geometry):
    side = 1 if signal.direction == Direction.BUY else -1
    first_open, first_high, first_low, first_close = rejection
    opening, high, low, close = confirmation
    wick = min(first_open, first_close) - first_low if side == 1 else first_high - max(first_open, first_close)
    price_range = high - low
    next_grid = geometry["line"] + side * geometry["grid"]
    return {
        "rejectionWick": wick / (first_high - first_low),
        "signedBody": side * (close - opening) / price_range if price_range else 0.0,
        "closeLocation": ((close - low if side == 1 else high - close) / price_range) if price_range else 0.5,
        "advances": side * (close - first_close) > 0,
        "relativeRange": price_range / signal.average_candle_size,
        "targetAtGrid": isclose(signal.structural_target_price, next_grid, rel_tol=0, abs_tol=1e-8),
    }


class GridWinData(GridLossData):
    def __init__(self, saved, candles, profiles):
        super().__init__(saved, candles, profiles)
        bar = TIMEFRAME_LENGTHS["M5"]
        closed = dict(zip(candles["time"] + bar, candles[["open", "high", "low", "close"]].itertuples(index=False, name=None)))
        profile = BASELINE.profile
        self.win_facts = {}
        for stamp, signal in profiles[profile].replay.signals.items():
            facts = self.facts[profile][stamp]
            geometry = self.geometry[profile][stamp]
            self.win_facts[stamp] = {
                **calendar_groups(stamp, facts), "direction": facts.direction,
                "minutesAfterOpen": facts.minutes_after_open, "stretch": geometry["stretch"],
                **confirmation_facts(signal, closed[stamp - bar], closed[stamp], geometry),
            }


class GridWinReplay(GridReplay):
    def __init__(self, data, trial, rule):
        self.filters = () if trial.entry in (BASELINE.entry, LATE_ENTRY) else tuple(
            WIN_FILTERS[name] for name in trial.entry.split(" + ")
        )
        super().__init__(data, replace(trial, entry=BASELINE.entry) if self.filters else trial, rule)

    def on_bar(self, context):
        signal = super().on_bar(context)
        if signal is None or not self.filters:
            return signal
        return signal if all(test(self.data.win_facts[context.current_time]) for test in self.filters) else None


def init_worker(data):
    global research
    research = data


def run_trial(task):
    return replay_case(research, task, GridReplay)


def run_loss_trial(task):
    return replay_case(research, task, GridLossReplay)


def run_win_trial(task):
    return replay_case(research, task, GridWinReplay)


def loss_rows(result, data, news, profile):
    rows = trade_rows(result, data, news, profile)
    for trade, row in zip(result.trades, rows, strict=True):
        geometry = data.geometry[profile][trade.signal_time]
        side = 1 if trade.direction == Direction.BUY else -1
        row.update(
            gridLine=geometry["line"], signalStretch=geometry["stretch"],
            entryStretch=side * (trade.entry_mid_price - geometry["line"]) / geometry["grid"],
            nextGridNetRewardR=geometry["reward"], gridToRecentRange=geometry["spacing"],
            grossPnl=trade.gross_pnl, costR=(trade.gross_pnl - trade.pnl) / trade.risk_cash,
        )
    return rows


def loss_summary(rows):
    losses = [row for row in rows if row["pnl"] < 0]
    cohorts = {
        "Entry within 15% of grid": lambda row: row["signalStretch"] <= 0.15,
        "Entry beyond 25% of grid": lambda row: row["signalStretch"] > 0.25,
        "Entry beyond 35% of grid": lambda row: row["signalStretch"] > 0.35,
        "Next grid offers under 1R net": lambda row: row["nextGridNetRewardR"] < 1,
        "Next grid offers at least 1R net": lambda row: row["nextGridNetRewardR"] >= 1,
        "Grid narrower than two recent ranges": lambda row: row["gridToRecentRange"] < 2,
        "Grid at least three recent ranges": lambda row: row["gridToRecentRange"] >= 3,
    }
    return {
        "lossExitReasons": dict(Counter(row["exitReason"] for row in losses)),
        "lossesWithPositiveGrossPnl": sum(row["grossPnl"] > 0 for row in losses),
        "medianCostR": median(row["costR"] for row in rows),
        "cohorts": {
            label: {
                "full": group_stats([row for row in rows if matches(row)]),
                "pre2026": group_stats([row for row in rows if row["period"] != "2026" and matches(row)]),
                "2026": group_stats([row for row in rows if row["period"] == "2026" and matches(row)]),
            }
            for label, matches in cohorts.items()
        },
    }


def shortlist(pool, cache):
    profiles = [replace(BASELINE, profile=name) for name in PROFILES]
    entries = screen(pool, cache, "Grid entries", [
        replace(trial, entry=entry) for trial in profiles
        for entry in ENTRY_CONDITIONS if not entry.startswith("Skip ")
    ], worker=run_trial)
    seeds = list(dict.fromkeys((entries[0], BASELINE)))
    brackets = screen(pool, cache, "Grid stops and targets", [
        replace(trial, stop=stop, target_r=target)
        for trial in seeds for stop in STOP_RULES for target in (None, 0.75, 1.0, 1.5, 2.0)
    ], worker=run_trial)
    fixed_target = next(trial for trial in brackets if trial.target_r is not None)
    one_to_one = replace(fixed_target, target_r=1.0)
    management = screen(pool, cache, "Grid trade management", [
        brackets[0], fixed_target, one_to_one,
        replace(one_to_one, management="Volatility target"),
        *(replace(fixed_target, management=protection.name) for protection in VARIANTS),
    ], worker=run_trial)
    finalists = list(dict.fromkeys([*profiles, *entries[:3], *brackets[:4], *management]))
    return management[0], finalists


def nearby_settings(trial):
    neighbors = [
        replace(trial, target_r=round(trial.target_r + shift, 2))
        for shift in (-0.10, 0.10)
    ] if trial.target_r is not None and trial.management != "Volatility target" else []
    if trial.stop not in ("Saved stop", FIXED_STOP):
        multiple, _, basis = trial.stop.partition("× ")
        neighbors.extend(replace(trial, stop=f"{float(multiple) * ratio:g}× {basis}") for ratio in (0.8, 1.2))
    return neighbors


def run_loss_audit(args, matrix, source, saved, candles, profiles, news):
    data = GridLossData(saved, candles, profiles)
    baseline = simulate(data, BASELINE, REFERENCE, full=True, replay_type=GridLossReplay)
    if baseline.total_trades != data.overview["totalTrades"] or abs(baseline.return_percent - data.overview["netReturnPercent"]) > 0.02:
        raise ValueError("Gold Grids loss audit did not reproduce the saved replay.")
    cache = {}
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        entries = screen(pool, cache, "Grid loss hypotheses", [
            replace(BASELINE, profile=name, entry=condition)
            for name in profiles for condition in ("All entries", *LOSS_FILTERS)
        ], worker=run_loss_trial)
        selected = entries[0]
        print(f"Loss-audit training selection: {selected}", flush=True)
        finalists = list(dict.fromkeys([
            *(replace(BASELINE, profile=name) for name in profiles),
            *(next(trial for trial in entries if trial.entry == condition) for condition in LOSS_FILTERS),
            *entries[:4],
        ]))
        evaluations = evaluate(pool, "Grid loss hypotheses shortlist", [
            (trial, REFERENCE) for trial in finalists
        ], worker=run_loss_trial)
    baseline_rows = loss_rows(baseline, data, news, BASELINE.profile)
    chosen = simulate(data, selected, REFERENCE, full=True, replay_type=GridLossReplay)
    chosen_rows = loss_rows(chosen, data, news, selected.profile)
    write_outputs(args.output, {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "method": ("Compare room to the next grid line, how far price has moved from the entry line, "
                   "and grid spacing versus recent candle range. Screen with information available at the signal close. "
                   "Expected reward uses estimated round-trip costs and the signal close in place of the future fill. "
                   "Use the same filter inputs for cost stress. Wider grid profiles are experimental."),
        "selection": asdict(selected), "training": list(cache.values()), "evaluations": evaluations,
        "baselineLossAudit": loss_summary(baseline_rows), "selectedLossAudit": loss_summary(chosen_rows),
        "baselinePaths": summarize_rows(baseline_rows), "selectedPaths": summarize_rows(chosen_rows),
        "trades": baseline_rows,
    })


def run_loss_followup(args, matrix, source, saved, candles, profiles, news):
    data = GridData(saved, candles, profiles)
    baseline = simulate(data, BASELINE, REFERENCE, full=True, replay_type=GridReplay)
    cases = [
        (BASELINE, REFERENCE),
        *((BASELINE, Rule(f"Close at {n} minutes if net P&L is zero or negative", n, True)) for n in (15, 30)),
        *((replace(BASELINE, stop_scale=scale), REFERENCE) for scale in (1.25, 1.5)),
        *((replace(BASELINE, profile=name), REFERENCE) for name in profiles if name != BASELINE.profile),
        (replace(BASELINE, profile="Three-candle hold, $7.50 grid", entry="Setup stop at least 2 ACS"), REFERENCE),
    ]
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        evaluations = evaluate(pool, "Grid loss follow-up", cases, worker=run_trial)
    write_outputs(args.output, {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "method": ("Replay stalled-trade exits on the original Grid hold, widen its initial stop while keeping "
                   "the final target, and compare longer holds with the original and experimental grid spacing."),
        "evaluations": evaluations, "trades": trade_rows(baseline, data, news, BASELINE.profile),
    })


def run_late_entry_targets(args, matrix, source, saved, candles, profiles):
    data = GridData(saved, candles, profiles)
    targets = (None, 2.0, 3.0)
    cases = [
        (replace(BASELINE, entry=entry, target_r=target), REFERENCE)
        for entry in (BASELINE.entry, LATE_ENTRY) for target in targets
    ]
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        evaluations = evaluate(pool, "Grid session timing and target comparison", cases, worker=run_trial)
    baseline = evaluations[0]["full"]
    if baseline["trades"] != data.overview["totalTrades"] or abs(baseline["netReturnPercent"] - data.overview["netReturnPercent"]) > 0.02:
        raise ValueError("Gold Grids timing and target comparison did not reproduce the saved replay.")

    trades = []
    for target in targets[1:]:
        trial = replace(BASELINE, entry=LATE_ENTRY, target_r=target)
        result = simulate(data, trial, REFERENCE, full=True, replay_type=GridReplay)
        for trade in result.trades:
            timezone, opening_minute = SESSIONS[trade.session]
            entry_local = trade.entry_time.astimezone(ZoneInfo(timezone))
            minutes = entry_local.hour * 60 + entry_local.minute - opening_minute
            risk = abs(trade.entry_price - trade.sl_price)
            if minutes <= 30 or not isclose(abs(trade.tp_price - trade.entry_price), target * risk):
                raise ValueError("A filtered Gold Grids trade did not match its entry time or target rule.")
            trades.append({
                "targetR": target, "tradeId": trade.id, "entry": trade.entry_time, "exit": trade.exit_time,
                "session": trade.session, "minutesAfterOpen": minutes, "direction": trade.direction.value,
                "entryPrice": trade.entry_price, "stopLoss": trade.sl_price, "takeProfit": trade.tp_price,
                "pnl": trade.pnl, "r": trade.r_multiple, "exitReason": trade.exit_reason,
            })
    write_outputs(args.output, {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "firstBar": candles["time"].iat[0], "lastBar": candles["time"].iat[-1],
        "method": ("Compare the original grid target, 2R, and 3R with and without the opening filter. "
                   "The first allowed M5 close is 35 minutes after the local London or New York open. "
                   "Use the saved structural stop and keep the same settings under both cost assumptions. "
                   "The trade export contains the filtered 2R and 3R replays at saved costs."),
        "evaluations": evaluations, "trades": trades,
    })


def win_stats(rows):
    winners = [row for row in rows if row["pnl"] > 0]
    fast = [row for row in winners if row["durationMinutes"] <= FAST_WIN_MINUTES]
    slow = [row for row in winners if row["durationMinutes"] > FAST_WIN_MINUTES]
    return {
        **group_stats(rows), "fastWins": len(fast),
        "fastWinRate": len(fast) / len(rows) if rows else None,
        "medianWinnerMinutes": median(row["durationMinutes"] for row in winners) if winners else None,
        "fastWinExpectancyR": group_stats(fast)["expectancyR"],
        "slowWinExpectancyR": group_stats(slow)["expectancyR"],
        "winsWithin5Minutes": sum(row["durationMinutes"] <= 5 for row in winners),
        "winsWithin15Minutes": sum(row["durationMinutes"] <= 15 for row in winners),
    }


def rank_win_patterns(rows):
    periods = {period: [row for row in rows if row["period"] == period] for period in WIN_PERIODS}
    patterns = []
    for family, conditions in WIN_CONDITIONS.items():
        for name, matches in conditions.items():
            comparisons = {}
            for period, cohort in (("full", rows), *periods.items()):
                group = win_stats([row for row in cohort if matches(row)])
                other = win_stats([row for row in cohort if not matches(row)])
                comparisons[period] = {"pattern": group, "other": other}
            early = [comparisons[period] for period in WIN_PERIODS[:2]]
            if any(min(pair["pattern"]["trades"], pair["other"]["trades"]) < 20 for pair in early):
                continue
            training_lift = min(pair["pattern"]["fastWinRate"] - pair["other"]["fastWinRate"] for pair in early)
            patterns.append({"family": family, "name": name, "trainingLift": training_lift, **comparisons})
    patterns.sort(key=lambda row: row["trainingLift"], reverse=True)
    distinct = []
    families = set()
    matched_ids = []
    training = [row for row in rows if row["period"] != "2026"]
    for pattern in patterns:
        if pattern["family"] in families:
            continue
        matches = WIN_FILTERS[pattern["name"]]
        ids = {row["tradeId"] for row in training if matches(row)}
        if any(len(ids & prior) / len(ids | prior) >= 0.85 for prior in matched_ids):
            continue
        distinct.append(pattern)
        families.add(pattern["family"])
        matched_ids.append(ids)
    return distinct, patterns


def speed_comparison(result):
    rows = [{
        "pnl": trade.pnl, "r": trade.r_multiple, "durationMinutes": (trade.exit_time - trade.entry_time).total_seconds() / 60,
    } for trade in result.trades]
    return {
        **win_stats(rows),
        "medianLoserMinutes": median(row["durationMinutes"] for row in rows if row["pnl"] < 0),
        "earlyFinishes": win_stats([row for row in rows if row["durationMinutes"] <= FAST_WIN_MINUTES]),
        "laterFinishes": win_stats([row for row in rows if row["durationMinutes"] > FAST_WIN_MINUTES]),
    }


def first_minute_stats(rows):
    measured = [row for row in rows if row["pathComplete"] and row["firstCloseR"] is not None]
    return {
        "netPositive": win_stats([row for row in measured if row["firstCloseR"] > 0]),
        "flatOrNegative": win_stats([row for row in measured if row["firstCloseR"] <= 0]),
    }


def qualifying_win_trials(evaluations, excluded_entries=()):
    grouped = defaultdict(list)
    for row in evaluations:
        grouped[tuple(row["trial"].values())].append(row)
    return [
        runs[0]["trial"] for runs in grouped.values()
        if runs[0]["trial"]["entry"] not in excluded_entries
        and {row["costs"] for row in runs} == {"saved", "50% higher"}
        and all(
            row[period]["trades"] >= 30 and row[period]["netReturnPercent"] > 0 and row[period]["expectancyR"] > 0
            for row in runs for period in ("train", "check")
        )
    ]


def run_win_audit(args, matrix, source, saved, candles, profiles, news):
    data = GridWinData(saved, candles, profiles)
    baseline = simulate(data, BASELINE, REFERENCE, full=True, replay_type=GridWinReplay)
    if baseline.total_trades != data.overview["totalTrades"] or abs(baseline.return_percent - data.overview["netReturnPercent"]) > 0.02:
        raise ValueError("Gold Grids win audit did not reproduce the saved replay.")
    rows = trade_rows(baseline, data, news, BASELINE.profile)
    for row, trade in zip(rows, baseline.trades, strict=True):
        row.update(data.win_facts[trade.signal_time])
    distinct, patterns = rank_win_patterns(rows)
    leads = [row["name"] for row in distinct if row["trainingLift"] > 0][:4]
    entries = [*leads, *(" + ".join(leads[:n]) for n in (2, 3) if len(leads) >= n)]
    print(f"Fast-win patterns selected before 2026: {leads}", flush=True)
    cases = [
        (replace(BASELINE, entry=entry, target_r=target), REFERENCE)
        for entry in (BASELINE.entry, LATE_ENTRY, *entries) for target in (None, 2.0, 3.0)
    ]
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        evaluations = evaluate(pool, "Grid fast-win conditions", cases, worker=run_win_trial)

    qualified = qualifying_win_trials(evaluations, (BASELINE.entry, LATE_ENTRY))
    speed = {"original": speed_comparison(baseline)}
    for target in (2.0, 3.0):
        trial = replace(BASELINE, entry=LATE_ENTRY, target_r=target)
        speed[f"late{target:g}R"] = speed_comparison(simulate(data, trial, REFERENCE, full=True, replay_type=GridWinReplay))
    write_outputs(args.output, {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"], "fastWinMinutes": FAST_WIN_MINUTES,
        "method": ("A fast win is a net profitable exit within two M5 candles. Rank pre-entry patterns "
                   "by the weaker increase in fast wins per trade before 2025 and during 2025, with at least 20 trades "
                   "per group in both periods. Compare the strongest non-duplicate patterns, then replay the leads "
                   "with the saved target, 2R, and 3R. Using the previously reviewed 2026 sample, report whether "
                   "both chronological periods have at least 30 trades and positive return and expectancy at both costs."),
        "topPatterns": distinct[:10], "patternScreen": patterns, "qualification": qualified,
        "speedComparison": speed, "firstMinute": first_minute_stats(rows), "evaluations": evaluations, "trades": rows,
    })


def run_win_followup(args, source, saved, candles, profiles, news):
    report = json.loads(args.output.read_text(encoding="utf-8"))
    if report["sourceResultId"] != source["resultId"] or "speedComparison" not in report:
        raise ValueError("The fast-win follow-up requires the matching Gold Grids win audit.")
    data = GridWinData(saved, candles, profiles)
    advance = "Confirmation close advances toward target"
    cases = [
        (replace(BASELINE, entry=f"{advance} + {condition}", target_r=3.0), REFERENCE)
        for condition in (LATE_ENTRY, "New York", "Close 35–100% of grid away",
                          "Rejection wick at least 65%", f"{LATE_ENTRY} + New York")
    ]
    neighbors = [replace(BASELINE, entry=advance, target_r=target) for target in (2.75, 3.25)]
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        if "replays" not in report:
            report["replays"] = evaluate(pool, "Grid advancing-confirmation follow-up", cases, worker=run_win_trial)
        if "sensitivity" not in report:
            report["sensitivity"] = evaluate(pool, "Grid advancing-confirmation target checks", [
                (trial, REFERENCE) for trial in neighbors
            ], worker=run_win_trial)
        candidates = [
            row for row in qualifying_win_trials(report["replays"])
            if "New York" in row["entry"].split(" + ")
        ]
        candidate_targets = [
            (replace(AsiaTrial(**candidate), target_r=target), REFERENCE)
            for candidate in candidates for target in (2.75, 3.25)
        ]
        if "candidateTargets" not in report:
            report["candidateTargets"] = evaluate(pool, "Grid New York candidate target checks", candidate_targets, worker=run_win_trial)
    report["followupMethod"] = (
        "After examining the full replay, combine the 3R advancing-confirmation lead with several entry filters "
        "and check nearby targets. These exploratory comparisons reuse all of the same history."
    )
    report["followupQualification"] = qualifying_win_trials(report["replays"])
    report["candidateTargetQualification"] = qualifying_win_trials(report["candidateTargets"])
    report["candidateSpeed"] = []
    for candidate in candidates:
        result = simulate(data, AsiaTrial(**candidate), REFERENCE, full=True, replay_type=GridWinReplay)
        rows = trade_rows(result, data, news, candidate["profile"])
        report["candidateSpeed"].append({
            "trial": candidate, **speed_comparison(result), "firstMinute": first_minute_stats(rows),
        })
    report["sensitivity"] = list({
        (tuple(row["trial"].values()), row["costs"]): row
        for row in (*report["sensitivity"], *report["candidateTargets"])
    }.values())
    write_outputs(args.output, report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("news", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    study = parser.add_mutually_exclusive_group()
    study.add_argument("--loss-audit", action="store_true")
    study.add_argument("--loss-followup", action="store_true")
    study.add_argument("--late-entry-targets", action="store_true")
    study.add_argument("--win-audit", action="store_true")
    study.add_argument("--win-followup", action="store_true")
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    news = json.loads(args.news.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    saved = saved_run(source["resultId"])
    candles = candles_for_run(saved, SYMBOL)
    definitions = WIDE_PROFILES if args.loss_audit else PROFILES
    if args.loss_followup:
        definitions = {
            BASELINE.profile: PROFILES[BASELINE.profile],
            "Three-candle hold": PROFILES["Three-candle hold"],
            "Three-candle hold, $7.50 grid": ("grid_hold", {"hold_candles": 3, "grid_size": 7.5}),
        }
    if args.late_entry_targets or args.win_audit or args.win_followup:
        definitions = {BASELINE.profile: PROFILES[BASELINE.profile]}
    print(f"Preparing {', '.join(definitions)}", flush=True)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        profiles = dict(pool.map(partial(prepare_profile, candles=candles, source=saved["config"]), definitions.items()))
    if args.loss_audit:
        run_loss_audit(args, matrix, source, saved, candles, profiles, news)
        return
    if args.loss_followup:
        run_loss_followup(args, matrix, source, saved, candles, profiles, news)
        return
    if args.late_entry_targets:
        run_late_entry_targets(args, matrix, source, saved, candles, profiles)
        return
    if args.win_audit:
        run_win_audit(args, matrix, source, saved, candles, profiles, news)
        return
    if args.win_followup:
        run_win_followup(args, source, saved, candles, profiles, news)
        return
    data = GridData(saved, candles, profiles)
    original = simulate(data, BASELINE, REFERENCE, full=True, replay_type=GridReplay)
    if original.total_trades != data.overview["totalTrades"] or abs(original.return_percent - data.overview["netReturnPercent"]) > 0.02:
        raise ValueError("Original Gold Grids replay differs from the saved baseline.")
    print(f"Reproduced {original.total_trades} trades and {original.return_percent:+.2f}%", flush=True)

    cache = {}
    with ProcessPoolExecutor(max_workers=args.workers, initializer=init_worker, initargs=(data,)) as pool:
        selected, finalists = shortlist(pool, cache)
        print(f"Training selection: {selected}", flush=True)
        selected_result = simulate(data, selected, REFERENCE, full=True, replay_type=GridReplay)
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
        rules = list({(rule.minutes, rule.losing_only, rule.omit, rule.omit_weekdays): rule for rule in rules}.values())
        evaluations = evaluate(pool, "Grid shortlist", [(trial, REFERENCE) for trial in finalists], worker=run_trial)
        replays = evaluate(pool, "Grid calendar and timed exits", [(selected, rule) for rule in rules], worker=run_trial)
        sensitivity = evaluate(pool, "Nearby grid settings", [
            (trial, REFERENCE) for trial in nearby_settings(selected)
        ], worker=run_trial)
    write_outputs(args.output, {
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "matrixId": matrix["jobId"], "sourceResultId": source["resultId"],
        "firstBar": candles["time"].iat[0], "lastBar": candles["time"].iat[-1],
        "method": ("Rank by the weaker expectancy before 2025 and during 2025, preferring 30+ trades in both. "
                   "Use 2026 as a previously reviewed comparison. News labels describe tracked US releases only."),
        "selection": asdict(selected), "training": list(cache.values()), "evaluations": evaluations,
        "replays": replays, "sensitivity": sensitivity, "diagnostics": groups,
        "originalDiagnostics": original_groups, "exitReview": paths, "trades": rows,
        "newsScope": news["scope"], "newsSources": news["archives"],
    })


if __name__ == "__main__":
    main()

