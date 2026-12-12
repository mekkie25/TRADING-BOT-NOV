"""Replay Gold M5 Pivot Break-and-Retest with observed range confirmation."""

import argparse
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
import csv
from dataclasses import asdict, replace
from functools import partial
from itertools import chain
from math import isfinite
from pathlib import Path

import pandas as pd
from fastapi.encoders import jsonable_encoder

from analysis.gold_asia_fade_study import calendar_year_returns
from analysis.gold_first_five_conditions import SYMBOL, full_metrics
from analysis.gold_pivot_context_study import BAR
from analysis.gold_pivot_retest_study import BASELINE, CONFIRMED_DEFAULT, CONFIRMED_PROFILES, prepare_profile
from analysis.two_gs_exit_study import CHECK_START, candles_for_run, higher_transaction_costs, saved_run, simulation_config
from analysis.two_gs_profit_protection_study import write_report
from engine.models import Direction
from engine.simulator import BacktestSimulator
from knowledge.consolidation import ConsolidationConfig, analyze_consolidations
from research.ai_research import StudyReplay, _period_results
from strategies.the_flip import playbook_inputs


DEFAULT = ConsolidationConfig()
FLAT = replace(DEFAULT, include_sloping=False)
DETECTORS = {
    "Trimmed wicks, all shapes": DEFAULT,
    "Trimmed wicks, flat": FLAT,
    "Full wicks, flat": replace(FLAT, boundary_method="wick_extremes"),
    "Bodies, flat": replace(FLAT, boundary_method="body_extremes"),
    **{f"Median band {multiple:.1f}×, flat": replace(FLAT, boundary_method="median_band", median_band_multiple=multiple)
       for multiple in (1.0, 1.5, 2.0)},
    "Trimmed wicks, mean size, flat": replace(FLAT, candle_size_method="mean"),
    "Trimmed wicks, wider near retest": replace(DEFAULT, retest_near_multiple=0.50),
    "Trimmed wicks, both confirmation levels": replace(DEFAULT, confirmation_reference="both"),
    "Trimmed wicks, projected retest": replace(DEFAULT, retest_reference="projected_edge"),
}
LINK_BARS = 3
LINK_DISTANCE = 1.0
WAIT_BARS = 6
HISTORY_BARS = 120


class RangeReplay(StudyReplay):
    def __init__(self, original, signals):
        super().__init__(original, {})
        self.signals = signals

    def on_bar(self, context):
        return self.signals.get(context.current_time)


def pivot_crossing(candles, index, signal, hold, lookback):
    prior = candles.iloc[max(0, index - lookback):index + 1 - hold]
    side = 1 if signal.direction == Direction.BUY else -1
    signed = side * (prior["close"] - signal.close_exit_level)
    crossed = signed.gt(0) & signed.shift().le(0) & prior["time"].diff().eq(BAR)
    matches = prior.loc[crossed, "time"]
    if not matches.empty:
        return matches.iat[-1] + BAR
    return None


def linked(pattern, pivot_time, pivot_price, direction):
    return (
        pattern.breakout_at is not None and pattern.direction == direction
        and abs(pattern.breakout_at - pivot_time) <= LINK_BARS * BAR
        and abs(pattern.breakout_level - pivot_price) <= LINK_DISTANCE * pattern.range.typical_candle_range
    )


def phase_at(pattern, stamp):
    """Interpret observations as of the requested timestamp, including after a full scan."""
    if pattern.breakout_at > stamp:
        return None
    if pattern.status in ("failed", "expired") and pattern.updated_at <= stamp:
        return None
    if pattern.confirmed_at is not None and pattern.confirmed_at <= stamp:
        return "confirmed"
    if pattern.retest_at is not None and pattern.retest_at <= stamp:
        return "retested"
    return "breakout"


def detect_case(task):
    name, config = task
    results = {}
    for (profile, stamp), (index, pivot_time, pivot_price, direction) in opportunities.items():
        if pivot_time is None:
            results[profile, stamp] = ()
            continue
        start = max(0, index + 1 - HISTORY_BARS)
        end = min(len(candles), index + 1 + WAIT_BARS)
        window = candles.iloc[start:end]
        report = analyze_consolidations(window, "M5", window["time"].iat[-1] + BAR, config, recent_limit=8 * len(window))
        results[profile, stamp] = tuple(
            pattern for pattern in chain(report.recent_breakouts, report.active_ranges)
            if linked(pattern, pivot_time, pivot_price, direction)
        )
    print(f"Detected {name}: {sum(bool(rows) for rows in results.values())} linked pivot opportunities", flush=True)
    return name, results


def prepare_detection(source_candles, entries):
    global candles, opportunities
    candles, opportunities = source_candles, entries


def same_close_signals(profile, source, detected, phases):
    return {
        stamp: signal for stamp, signal in source.items()
        if any(phase_at(pattern, stamp) in phases for pattern in detected[profile, stamp])
    }


def delayed_signals(candles, profile, native, detected):
    """Wait for the linked range's confirmation within the original London window."""
    settings = native.parameters
    market, _ = playbook_inputs(candles, "M5", SYMBOL, settings, None)
    market["ema_200"] = market["close"].ewm(span=200, min_periods=200, adjust=False).mean()
    market["daily_open"] = market.groupby("broker_day")["open"].transform("first")
    narrow_bars = int(settings.get("pivot_narrow_bars", 5))
    narrow_width = market["high"].rolling(narrow_bars).max() - market["low"].rolling(narrow_bars).min()
    market["near_pivot"] = narrow_width.le(float(settings.get("pivot_narrow_acs", 1.0)) * market["acs"]) & (
        market["close"].sub(market["pivot"]).abs().le(float(settings.get("pivot_narrow_acs", 1.0)) * market["acs"])
    )
    positions = dict(zip(market["closed_at"], market.index))
    signals, origin = {}, {}
    for stamp, signal in sorted(native.replay.signals.items()):
        times = sorted({pattern.confirmed_at for pattern in detected[profile, stamp]
                        if pattern.confirmed_at is not None and stamp <= pattern.confirmed_at <= stamp + WAIT_BARS * BAR})
        # The same-close test also accepts confirmations that were already available.
        if any(phase_at(pattern, stamp) == "confirmed" for pattern in detected[profile, stamp]):
            times = [stamp, *(time for time in times if time > stamp)]
        if not times:
            continue
        side = 1 if signal.direction == Direction.BUY else -1
        initial = positions[stamp]
        for confirmed in times:
            if confirmed == stamp:
                signals.setdefault(stamp, signal)
                origin.setdefault(stamp, stamp)
                break
            end = positions[confirmed]
            row = market.iloc[end]
            between = market.iloc[initial:end + 1]
            if (
                row.session_day != market["session_day"].iat[initial]
                or not row.entry_allowed or row.session_minute >= int(settings.get("entry_window_min", 90))
                or row.near_pivot or not isfinite(row.acs) or row.acs <= 0
                or not between["time"].diff().iloc[1:].eq(BAR).all()
                or not (side * (between["close"] - signal.close_exit_level)).gt(0).all()
            ):
                continue
            levels = (("200 EMA", row.ema_200), ("Daily Flip", row.daily_open), ("VWAP", row.vwap))
            reasons = [label for label, value in levels if side * (row.close - value) > 0]
            if abs(row.close - (row.pdl if side == 1 else row.pdh)) <= row.acs:
                reasons.append("Previous-day extreme")
            if not reasons:
                continue
            changes = {"average_candle_size": float(row.acs), "confluence_reasons": reasons,
                       "confluence_count": len(reasons)}
            if signal.sl_mode == "structural":
                stop_distance = side * (row.close - signal.structural_stop_price)
                if stop_distance <= 0:
                    continue
                changes["stop_distance"] = stop_distance
            if signal.tp_mode == "structural":
                distance = side * (signal.structural_target_price - row.close)
                if distance <= 0:
                    continue
                changes["target_distance"] = distance
            signals.setdefault(confirmed, replace(signal, **changes))
            origin.setdefault(confirmed, stamp)
            break
    return signals, origin


def prepare_replay(source_candles, saved, originals):
    global replay_candles, source_config, profiles, cost_config
    replay_candles, source_config, profiles = source_candles, saved["config"], originals
    cost_config = simulation_config(saved, SYMBOL)


def replay_case(task):
    profile, label, signals, cost_label = task
    config = higher_transaction_costs(cost_config) if cost_label == "50% higher" else cost_config
    replay = RangeReplay(profiles[profile], signals)
    result = BacktestSimulator(
        replay_candles, replay, source_config["startingBalance"], min(source_config["riskPerTradePercent"], 1.0),
        symbol=SYMBOL, config=config,
    ).run()
    start_balance = source_config["startingBalance"]
    full = {**full_metrics(result), "wins": result.wins, "losses": result.losses,
            "netPnl": result.return_percent * start_balance / 100}
    trades = {trade.signal_time: {"entryAt": trade.entry_time, "pnl": trade.pnl, "r": trade.r_multiple}
              for trade in result.trades}
    print(f"{profile} / {label} / {cost_label}: {result.total_trades} trades, {result.return_percent:+.2f}%", flush=True)
    return {"profile": profile, "condition": label, "costs": cost_label, "signals": len(signals), "full": full,
            **_period_results(result, CHECK_START), "annual": calendar_year_returns(result, start_balance)}, trades


def write_signals(path, rows):
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(jsonable_encoder(rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("result_id")
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    saved = saved_run(args.result_id)
    source_candles = candles_for_run(saved, SYMBOL)
    original_profile = BASELINE.profile
    definitions = {profile: CONFIRMED_PROFILES[profile] for profile in (original_profile, CONFIRMED_DEFAULT)}
    with ProcessPoolExecutor(max_workers=min(2, args.workers)) as pool:
        originals = dict(pool.map(partial(prepare_profile, candles=source_candles, source=saved["config"]), definitions.items()))
    positions = dict(zip(source_candles["time"] + BAR, source_candles.index))
    entries = {}
    for profile, native in originals.items():
        for stamp, signal in native.replay.signals.items():
            index = positions[stamp]
            crossing = pivot_crossing(source_candles, index, signal, int(native.parameters.get("hold_candles", 2)),
                                      int(native.parameters.get("pivot_retest_bars", 12)))
            entries[profile, stamp] = (index, crossing, signal.close_exit_level,
                                       "bullish" if signal.direction == Direction.BUY else "bearish")
    with ProcessPoolExecutor(max_workers=args.workers, initializer=prepare_detection,
                             initargs=(source_candles, entries)) as pool:
        detection = dict(pool.map(detect_case, DETECTORS.items()))

    default = next(iter(DETECTORS))
    cases = []
    audit = []
    for profile, native in originals.items():
        source = native.replay.signals
        cases.append((profile, "Baseline", source))
        for name, detected in detection.items():
            confirmed = same_close_signals(profile, source, detected, {"confirmed"})
            cases.append((profile, name, confirmed))
            for stamp in source:
                matches = detected[profile, stamp]
                known = [pattern for pattern in matches if phase_at(pattern, stamp) is not None]
                confirmed_at_stamp = [pattern for pattern in known if phase_at(pattern, stamp) == "confirmed"]
                retested = [pattern for pattern in known if phase_at(pattern, stamp) in ("confirmed", "retested")]
                audit.append({"profile": profile, "signalAt": stamp, "method": name, "pivotLevel": entries[profile, stamp][2],
                              "pivotCrossAt": entries[profile, stamp][1], "direction": entries[profile, stamp][3],
                              "linkedBreak": bool(known), "linkedRetest": bool(retested),
                              "confirmed": bool(confirmed_at_stamp),
                              "nearRetest": any(pattern.retest_type == "near" for pattern in retested),
                              "pauseKnown": any(pattern.pause_detected_at is not None and pattern.pause_detected_at <= stamp
                                                for pattern in known),
                              "confirmedShapes": ", ".join(sorted({pattern.range.shape for pattern in confirmed_at_stamp}))})
        if profile == original_profile:
            detected = detection[default]
            cases += [
                (profile, "Linked break", same_close_signals(profile, source, detected, {"breakout", "retested", "confirmed"})),
                (profile, "Linked retest", same_close_signals(profile, source, detected, {"retested", "confirmed"})),
            ]
            delayed, origins = delayed_signals(source_candles, profile, native, detected)
            cases.append((profile, "Wait up to 30 minutes", delayed))

    tasks = [(profile, label, signals, cost) for profile, label, signals in cases for cost in ("saved", "50% higher")]
    # Runs that select the same source signals need only one simulation per cost level.
    groups = defaultdict(list)
    for index, (profile, label, signals, cost) in enumerate(tasks):
        signal_sources = tuple(sorted((stamp, origins.get(stamp, stamp) if label == "Wait up to 30 minutes" else stamp)
                                      for stamp in signals))
        groups[profile, cost, signal_sources].append(index)
    with ProcessPoolExecutor(max_workers=args.workers, initializer=prepare_replay,
                             initargs=(source_candles, saved, originals)) as pool:
        unique = pool.map(replay_case, [tasks[indexes[0]] for indexes in groups.values()])
        evaluated = {
            index: ({**result, "condition": tasks[index][1]}, trades)
            for indexes, (result, trades) in zip(groups.values(), unique) for index in indexes
        }
    rows = [evaluated[index][0] for index in range(len(tasks))]
    baseline = rows[0]["full"]
    if (baseline["trades"] != saved["overview"]["totalTrades"]
            or abs(baseline["netReturnPercent"] - saved["overview"]["netReturnPercent"]) > 0.02):
        raise ValueError("Gold pivot baseline did not reproduce the saved replay.")
    by_condition = {(profile, label): evaluated[index][1] for index, (profile, label, _, cost) in enumerate(tasks) if cost == "saved"}
    for row in audit:
        key = row["profile"], row["signalAt"]
        original_trade = by_condition[key[0], "Baseline"].get(key[1])
        filtered_trade = by_condition[key[0], row["method"]].get(key[1])
        row.update(baselinePnl=original_trade["pnl"] if original_trade else None,
                   filteredPnl=filtered_trade["pnl"] if filtered_trade else None)
    shifted = {stamp: origin for stamp, origin in origins.items() if stamp != origin}
    delayed_fills = by_condition[original_profile, "Wait up to 30 minutes"]
    write_report(args.output, jsonable_encoder({
        "label": "Prototype - unverified", "sourceResultId": args.result_id, "symbol": SYMBOL, "timeframe": "M5",
        "firstCandle": source_candles["time"].iat[0], "lastCandle": source_candles["time"].iat[-1], "candles": len(source_candles),
        "startingBalance": saved["config"]["startingBalance"], "costs": saved["config"]["costs"],
        "linkDistanceInTypicalCandleRanges": LINK_DISTANCE, "linkBarsEitherSideOfPivotCross": LINK_BARS,
        "detectorHistoryCandlesAtSignal": HISTORY_BARS, "maximumWaitBarsAfterSignal": WAIT_BARS,
        "detectors": {name: asdict(config) for name, config in DETECTORS.items()},
        "shiftedSignals": [{"originalSignalAt": origin, "confirmationAt": stamp, "fill": delayed_fills.get(stamp)}
                           for stamp, origin in sorted(shifted.items())],
        "replays": rows,
    }))
    write_signals(args.output.with_name(args.output.stem + "_signals.csv"), audit)


if __name__ == "__main__":
    main()
