"""Compare break-even and profit protection on the saved 2GS M5 matrix."""

import argparse
import json
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass
from math import isfinite
from pathlib import Path

from analysis.two_gs_exit_study import CHECK_START, candles_for_run, saved_run, simulation_config
from engine.models import Direction
from engine.simulator import BacktestSimulator
from research.ai_research import StudyReplay, _period_results, _prepare_strategy


@dataclass(frozen=True)
class Protection:
    name: str
    break_even: float
    partial_at: float | None = None
    partial_percent: float = 0.0
    lock_at: float | None = None
    lock_fraction: float = 0.0


VARIANTS = (
    Protection("BE 70%", 0.70),
    Protection("BE 75%", 0.75),
    Protection("BE 80%", 0.80),
    Protection("BE 70% + close 10% at 80%", 0.70, partial_at=0.80, partial_percent=10.0),
    Protection("BE 70% + lock 10% at 80%", 0.70, lock_at=0.80, lock_fraction=0.10),
)
PARTIAL_LABEL = "profit_protection_partial"


def target_price_at(trade, fraction):
    side = 1 if trade.direction == Direction.BUY else -1
    if trade.tp_price is None or not isfinite(trade.tp_price) or side * (trade.tp_price - trade.entry_price) <= 0:
        return None
    return trade.entry_price + fraction * (trade.tp_price - trade.entry_price)


class ProfitProtectionSimulator(BacktestSimulator):
    """Apply study-only protection using the existing fill and stop-priority engine."""

    def __init__(self, *args, protection, **kwargs):
        super().__init__(*args, **kwargs)
        self.protection = protection
        self.eligible_trades = 0
        self.break_even_activations = 0
        self.lock_activations = 0
        self._lock_armed = False

    def _set_partial(self, trade):
        level = target_price_at(trade, self.protection.partial_at)
        targets = [target for target in trade.partial_targets if target[2] != PARTIAL_LABEL]
        if level is not None:
            targets.append((level, self.protection.partial_percent, PARTIAL_LABEL))
        trade.partial_targets = sorted(targets, key=lambda target: target[0], reverse=trade.direction == Direction.SELL)

    def _open_position(self, signal, atr, signal_time, entry_bar):
        trade = super()._open_position(signal, atr, signal_time, entry_bar)
        self._lock_armed = False
        if trade is not None and target_price_at(trade, self.protection.break_even) is not None:
            self.eligible_trades += 1
            # Each tested threshold replaces the original break-even trigger for eligible trades.
            trade.break_even_rule = "none"
            if self.protection.partial_at is not None:
                # Managed exits record the partial and deduct it from remaining position size.
                trade.managed_exit = True
                self._set_partial(trade)
        return trade

    def _add_to_position(self, trade, candle):
        before = trade.size_lots
        super()._add_to_position(trade, candle)
        if trade.size_lots > before and any(label == PARTIAL_LABEL for _, _, label in trade.partial_targets):
            self._set_partial(trade)

    def _process_exits(self, trade, candle):
        super()._process_exits(trade, candle)
        if self.open_trade is not trade:
            return
        progress = target_price_at(trade, self.protection.break_even)
        if progress is None:
            return
        side = 1 if trade.direction == Direction.BUY else -1
        half_spread = self.config.spread_pips * self.config.pip_size / 2
        quote = float(candle.high if side == 1 else candle.low) - side * half_spread
        if not trade.break_even_active and side * (quote - progress) >= 0:
            trade.break_even_active = True
            self.break_even_activations += 1
        if self.protection.lock_at is not None and not self._lock_armed:
            lock_trigger = target_price_at(trade, self.protection.lock_at)
            if side * (quote - lock_trigger) >= 0:
                self._lock_armed = True
                level = target_price_at(trade, self.protection.lock_fraction)
                active_stop = trade.trailing_stop_price if trade.trailing_stop_price is not None else trade.sl_price
                if side * (level - active_stop) > 0:
                    trade.trailing_stop_price = level
                    self.lock_activations += 1


def report_result(result):
    later = [trade for trade in result.trades if trade.entry_time >= CHECK_START]
    periods = _period_results(result, CHECK_START)
    periods["check"]["winRate"] = 100 * sum(trade.pnl > 0 for trade in later) / len(later) if later else None
    return {
        "trades": result.total_trades, "wins": result.wins, "losses": result.losses,
        "zeroPnlTrades": result.breakeven, "winRate": result.win_rate,
        "netProfit": result.net_profit, "netReturnPercent": result.return_percent,
        "profitFactor": result.profit_factor, "maxDrawdownPercent": result.max_drawdown_percent,
        "expectancyR": result.expectancy_r,
        "tradesWithTarget": sum(target_price_at(trade, 1.0) is not None for trade in result.trades),
        "entriesWithoutTarget": sum(target_price_at(trade, 1.0) is None for trade in result.trades),
        "breakEvenStopExits": sum(trade.exit_reason == "break_even_stop" for trade in result.trades),
        "training": periods["train"], "check2026": periods["check"],
    }


def evaluate_pair(row):
    saved = saved_run(row["resultId"])
    symbol = row["pair"]
    source = saved["config"]
    candles = candles_for_run(saved, symbol)
    strategy = _prepare_strategy(candles, source, symbol, {})
    config = simulation_config(saved, symbol)
    risk = min(source["riskPerTradePercent"], 1.0)
    args = (candles, StudyReplay(strategy, {}), source["startingBalance"], risk)
    baseline = BacktestSimulator(*args, symbol=symbol, config=config).run()
    source_overview = saved["overview"]
    if baseline.total_trades != source_overview["totalTrades"] or abs(baseline.return_percent - source_overview["netReturnPercent"]) > 0.02:
        raise ValueError("The original replay did not reproduce the saved trade count and return.")
    original = report_result(baseline)
    del baseline
    results = {}
    for variant in VARIANTS:
        if not original["tradesWithTarget"]:
            results[variant.name] = {**original, "breakEvenMoves": 0, "profitLocks": 0, "tenPercentPartials": 0}
            continue
        sim = ProfitProtectionSimulator(*args, symbol=symbol, config=config, protection=variant)
        replay = sim.run()
        results[variant.name] = {
            **report_result(replay), "breakEvenMoves": sim.break_even_activations, "profitLocks": sim.lock_activations,
            "tenPercentPartials": sum(any(fill.reason == PARTIAL_LABEL for fill in trade.exit_fills) for trade in replay.trades),
        }
        del replay, sim
    return {"strategy": row["strategy"], "pair": symbol, "status": "completed",
            "sourceResultId": row["resultId"], "original": original, "variants": results}


def write_report(path, report):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    matrix = json.loads(args.matrix.read_text(encoding="utf-8"))
    report = {
        "label": "Prototype - unverified", "status": "running", "sourceMatrix": matrix["jobId"],
        "checkStart": CHECK_START.isoformat(), "variants": [variant.name for variant in VARIANTS],
        "method": (
            "Reproduce each saved execution using its original candles, entries, costs and risk settings. "
            "Measure progress from the filled entry to the executable target using bid for longs and ask for shorts. "
            "Move stops only after the trigger candle, with entry-price break-even before any exit charges. "
            "Use original management for entries without an executable target. Partial exits use the broker lot step "
            "and minimum size. Variants are fixed across the full history and scored separately from January 2026."
        ),
        "results": [],
    }
    with ProcessPoolExecutor(max_workers=args.workers) as executor:
        futures = {executor.submit(evaluate_pair, row): row for row in matrix["results"]}
        for index, future in enumerate(as_completed(futures), 1):
            row = futures[future]
            try:
                result = future.result()
            except Exception as error:
                result = {"strategy": row["strategy"], "pair": row["pair"], "status": "error",
                          "error": f"{type(error).__name__}: {error}"}
            report["results"].append(result)
            print(f"{index}/{len(futures)} {row['strategy']} {row['pair']}: {result.get('error', 'completed')}", flush=True)
            write_report(args.output, report)
    order = {(row["strategy"], row["pair"]): i for i, row in enumerate(matrix["results"])}
    report["results"].sort(key=lambda row: order[(row["strategy"], row["pair"])])
    report["status"] = "completed"
    write_report(args.output, report)


if __name__ == "__main__":
    main()
