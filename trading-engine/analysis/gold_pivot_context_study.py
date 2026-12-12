"""Measure higher-timeframe pivot context and breakout preparation on saved Gold trades."""

import argparse
import csv
import json
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from pathlib import Path

import pandas as pd
from fastapi.encoders import jsonable_encoder

from analysis.gold_asia_fade_study import AsiaTrial
from analysis.gold_first_five_conditions import SYMBOL
from analysis.gold_first_five_trade_review import group_stats
from analysis.gold_orb_study import REFERENCE, simulate
from analysis.gold_pivot_retest_study import (
    BASELINE, CONFIRMED_DEFAULT, CONFIRMED_PROFILES, STRATEGY, PivotData, PivotReplay, prepare_profile,
)
from analysis.two_gs_exit_study import CHECK_START, candles_for_run, saved_run
from analysis.two_gs_profit_protection_study import write_report
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from strategies.two_gs_pivot_retest import prepared_levels


HIGHER_PIVOTS = {"weekly": ("W", "H4"), "monthly": ("M", "D1"), "yearly": ("Y", "W1")}
BAR = TIMEFRAME_LENGTHS["M5"]


def prior_period_levels(candles, periods, chart):
    """Exclude a clipped first period and any missing immediately preceding period."""
    levels = prepared_levels(candles, periods, chart)
    observed = periods.drop_duplicates().sort_values().tolist()
    have_prior = {
        current for previous, current in zip(observed[1:], observed[2:])
        if previous + 1 == current
    }
    return levels.where(periods.isin(have_prior))


def pivot_obstacles(levels, entry, target, stop, side):
    risk = abs(entry - stop)
    if risk <= 0:
        return []
    return sorted((
        {"period": name, "level": key, "price": float(price), "distanceR": float(side * (price - entry) / risk)}
        for name, row in levels.items() for key, price in row.items()
        if pd.notna(price) and 0 < side * (price - entry) < side * (target - entry)
    ), key=lambda row: row["distanceR"])


def preparation(candles, index, pivot, side, hold, lookback, daily_levels):
    start = max(0, index - lookback)
    previous = candles.iloc[start:index - hold + 1]
    signed = side * (previous["close"] - pivot)
    crossed = signed.gt(0) & signed.shift().le(0) & previous["time"].diff().eq(BAR)
    matches = crossed.to_numpy().nonzero()[0]
    if not len(matches):
        return {}
    break_index = start + int(matches[-1])
    breakout = candles.iloc[break_index]
    confirmation = candles.iloc[index]
    breakout_extreme = breakout["high"] if side == 1 else breakout["low"]
    retest = candles.iloc[index - hold + 1:index]
    retest_extreme = (retest["high"].max() if side == 1 else retest["low"].min()) if not retest.empty else None
    facts = {
        "breakoutAt": breakout["time"] + BAR,
        "confirmationBeyondBreakoutClose": bool(side * (confirmation["close"] - breakout["close"]) > 0),
        "confirmationBeyondBreakoutWick": bool(side * (confirmation["close"] - breakout_extreme) > 0),
        "confirmationBeyondRetestArea": bool(side * (confirmation["close"] - retest_extreme) > 0)
        if retest_extreme is not None else None,
    }
    approach = candles.iloc[max(0, break_index - 12):break_index]
    if len(approach) != 12 or not approach["time"].diff().iloc[1:].eq(BAR).all() or approach["time"].iat[-1] + BAR != breakout["time"]:
        return facts
    average = float((approach["high"] - approach["low"]).mean())
    if average <= 0:
        return facts
    net = float(approach["close"].iat[-1] - approach["close"].iat[0])
    path = float(approach["close"].diff().abs().sum())
    efficiency = abs(net) / path if path else 0.0
    neighbor = min((level for level in daily_levels if pd.notna(level) and side * (pivot - level) > 1e-8),
                   key=lambda level: abs(pivot - level), default=None)
    in_band = bool(approach["close"].between(min(neighbor, pivot), max(neighbor, pivot)).all()) if neighbor is not None else None
    return {
        **facts, "approachEfficiency": efficiency, "advanceBeforeBreakAcs": side * net / average,
        "extendedApproach": side * net >= 2 * average and efficiency > 0.30,
        "consolidatingApproach": efficiency <= 0.30,
        "allApproachClosesInAdjacentDailyBand": in_band,
    }


def context_rows(result, data, trial, positions, daily, higher):
    strategy = data.profiles[trial.profile]
    hold = int(strategy.parameters.get("hold_candles", 2))
    lookback = int(strategy.parameters.get("pivot_retest_bars", 12))
    rows = []
    for trade in result.trades:
        index = positions[trade.signal_time]
        levels = {name: frame.iloc[index] for name, frame in higher.items()}
        side = 1 if trade.direction == Direction.BUY else -1
        signal = strategy.replay.signals[trade.signal_time]
        obstacles = pivot_obstacles(levels, trade.entry_price, trade.tp_price, trade.sl_price, side)
        below_or_above_weekly = levels["weekly"]["P"]
        close = data.candles["close"].iat[index]
        rows.append({
            "profile": trial.profile, "signalAt": trade.signal_time, "entryAt": trade.entry_time,
            "direction": trade.direction.value, "pivotPrice": float(signal.close_exit_level),
            "pnl": float(trade.pnl), "r": float(trade.r_multiple),
            "period": "2026" if trade.entry_time >= CHECK_START else str(trade.entry_time.year),
            "weeklyCentralAlignment": bool(side * (close - below_or_above_weekly) > 0) if pd.notna(below_or_above_weekly) else None,
            **{f"{name}Obstacle": any(row["period"] == name for row in obstacles) if pd.notna(levels[name]["P"]) else None
               for name in levels},
            "nearestObstacleR": obstacles[0]["distanceR"] if obstacles else None, "obstacles": obstacles,
            "m5EmaConfluence": "200 EMA" in signal.confluence_reasons,
            **preparation(data.candles, index, signal.close_exit_level, side, hold, lookback, daily.iloc[index]),
        })
    return rows


def comparisons(rows):
    fields = (
        "weeklyObstacle", "monthlyObstacle", "yearlyObstacle", "weeklyCentralAlignment", "m5EmaConfluence",
        "confirmationBeyondBreakoutClose", "confirmationBeyondBreakoutWick", "confirmationBeyondRetestArea",
        "extendedApproach", "consolidatingApproach", "allApproachClosesInAdjacentDailyBand",
    )
    return {
        field: {
            label: group_stats([row for row in rows if row.get(field) is value])
            for label, value in (("yes", True), ("no", False), ("unavailable", None))
        }
        for field in fields
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    source = next(row for row in matrix["results"] if (row["strategy"], row["pair"]) == (STRATEGY, SYMBOL))
    saved = saved_run(source["resultId"])
    candles = candles_for_run(saved, SYMBOL)
    definitions = {name: CONFIRMED_PROFILES[name] for name in (BASELINE.profile, CONFIRMED_DEFAULT)}
    with ProcessPoolExecutor(max_workers=2) as pool:
        profiles = dict(pool.map(partial(prepare_profile, candles=candles, source=saved["config"]), definitions.items()))
    data = PivotData(saved, candles, profiles)
    broker_day = (candles["time"].dt.tz_convert("America/New_York").dt.tz_localize(None) + pd.Timedelta(hours=7)).dt.normalize()
    daily = prepared_levels(candles, broker_day, "M5")
    higher = {name: prior_period_levels(candles, broker_day.dt.to_period(freq), chart)
              for name, (freq, chart) in HIGHER_PIVOTS.items()}
    positions = dict(zip(candles["time"] + BAR, range(len(candles))))
    rows = []
    groups = {}
    for name in definitions:
        trial = AsiaTrial(name)
        result = simulate(data, trial, REFERENCE, full=True, replay_type=PivotReplay)
        if name == BASELINE.profile and (result.total_trades != saved["overview"]["totalTrades"]
                                        or abs(result.return_percent - saved["overview"]["netReturnPercent"]) > 0.02):
            raise ValueError("The original Gold pivot replay did not match the saved result.")
        cohort = context_rows(result, data, trial, positions, daily, higher)
        rows.extend(cohort)
        groups[name] = {"overall": group_stats(cohort), "conditions": comparisons(cohort)}
        print(f"{name}: {len(cohort)} trades annotated", flush=True)
    report = jsonable_encoder({
        "label": "Prototype - unverified", "symbol": SYMBOL, "strategy": STRATEGY, "timeframe": "M5",
        "sourceResultId": source["resultId"], "matrixId": matrix["jobId"],
        "method": ("Compare actual historical fills and targets with pivots from prior completed New York broker-date weeks, "
                   "months, and years. Exclude any clipped first aggregate and missing immediately prior aggregate. "
                   "Weekly P alignment is a price-location observation. Test two readings of advancing beyond the original "
                   "breakout: its close and its extreme. Pre-breakout measures use twelve contiguous M5 bars before the "
                   "breakout, excluding the breakout bar. These comparisons describe existing fills and are not filter replays."),
        "cohorts": groups,
    })
    write_report(args.output, report)
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with args.output.with_name(args.output.stem + "_trades.csv").open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows({**row, "obstacles": json.dumps(row["obstacles"])} for row in jsonable_encoder(rows))


if __name__ == "__main__":
    main()

