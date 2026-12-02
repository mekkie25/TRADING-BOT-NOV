"""Tests for the analysis that fills the result tabs after a backtest."""

import unittest
from datetime import timedelta

import numpy as np
import pandas as pd

from analytics.backtest_analysis import (
    SL_MULTIPLES,
    TP_MULTIPLES,
    analyse_backtest,
    empty_analysis,
    replay_trade_r,
)
from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, BacktestSimulator

SL = 1.0
TP = 2.0


def make_candles(count: int = 1500) -> pd.DataFrame:
    generator = np.random.default_rng(7)
    times = pd.date_range("2025-01-01", periods=count, freq="h", tz="UTC")
    close = 1.10 + np.cumsum(generator.normal(0, 0.0006, count))
    open_ = np.concatenate([[1.10], close[:-1]])
    high = np.maximum(open_, close) + generator.uniform(0, 0.0004, count)
    low = np.minimum(open_, close) - generator.uniform(0, 0.0004, count)
    return pd.DataFrame({"time": times, "open": open_, "high": high, "low": low, "close": close})


class EverySoOften:
    """A plain strategy: a signal every 25 candles, alternating buy and sell."""

    name = "every_so_often"
    timeframe = "H1"
    symbols = ["EURUSD"]

    def __init__(self):
        self.signals = {}
        self._count = 0

    def on_bar(self, ctx):
        self._count += 1
        if len(ctx.df) < 60 or self._count % 25 != 0:
            return None
        direction = Direction.BUY if (self._count // 25) % 2 == 0 else Direction.SELL
        signal = Signal(
            direction=direction,
            sl_atr_multiple=SL,
            tp_atr_multiple=TP,
            session="London",
            confluence_count=(self._count // 25) % 5,
        )
        self.signals[ctx.current_time] = signal
        return signal


class AnalysisAgainstTheRealSimulatorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.candles = make_candles()
        cls.config = BacktestConfig()
        cls.strategy = EverySoOften()
        cls.sim = BacktestSimulator(
            df=cls.candles, strategy=cls.strategy, starting_balance=10000.0,
            risk_percent=2.0, config=cls.config,
        )
        cls.result = cls.sim.run()
        cls.analysis = analyse_backtest(
            cls.result.trades, cls.strategy.signals, cls.sim.df, cls.sim._atr_values,
            "H1", cls.config, 10000.0, 2.0,
        )

    def test_there_are_trades_to_check(self):
        self.assertGreater(len(self.result.trades), 10)

    def test_replay_reproduces_every_real_trade_exactly(self):
        for trade in self.result.trades:
            entry_index = int(self.sim.df.index[self.sim.df["time"] == pd.Timestamp(trade.entry_time)][0])
            atr = float(self.sim._atr_values.iloc[entry_index - 1])
            replayed = replay_trade_r(
                trade.direction, trade.entry_mid_price, atr, SL, TP,
                self.sim.df["open"].to_numpy()[entry_index:],
                self.sim.df["high"].to_numpy()[entry_index:],
                self.sim.df["low"].to_numpy()[entry_index:],
                self.sim.df["close"].to_numpy()[entry_index:],
                self.config,
            )
            self.assertAlmostEqual(replayed, trade.r_multiple, places=6, msg=trade.id)

    def test_excursions_agree_with_how_each_trade_ended(self):
        half_spread = self.config.spread_pips * self.config.pip_size / 2
        points = {point["tradeId"]: point for point in self.analysis["maeMfe"]}
        for trade in self.result.trades:
            point = points[trade.id]
            stop_distance = abs(trade.entry_mid_price - trade.sl_price)
            self.assertGreaterEqual(point["maeR"], 0.0)
            self.assertGreaterEqual(point["mfeR"], 0.0)
            if trade.exit_reason.startswith("stop_loss"):
                self.assertGreaterEqual(point["maeR"], 1.0 - half_spread / stop_distance - 0.006)
            if trade.exit_reason.startswith("take_profit"):
                target_in_r = abs(trade.tp_price - trade.entry_mid_price) / stop_distance
                self.assertGreaterEqual(point["mfeR"], target_in_r - 0.006)

    def test_every_tab_is_filled(self):
        analysis = self.analysis
        self.assertTrue(analysis["marketConditions"]["bySession"])
        self.assertTrue(analysis["marketConditions"]["byVolatility"])
        self.assertTrue(analysis["setupGrades"])
        self.assertEqual(len(analysis["slTpOptimizer"]["cells"]), len(SL_MULTIPLES) * len(TP_MULTIPLES))
        self.assertTrue(analysis["robustness"]["walkForwardFolds"])
        self.assertTrue(analysis["robustness"]["monteCarloDistribution"])
        self.assertEqual(len(analysis["tradeDetails"]), len(self.result.trades))

    def test_bucket_trade_counts_add_up(self):
        total = len(self.result.trades)
        for name, buckets in self.analysis["marketConditions"].items():
            with self.subTest(grouping=name):
                self.assertEqual(sum(bucket["trades"] for bucket in buckets), total)

    def test_labels_do_not_use_candles_after_the_signal(self):
        changed = self.sim.df.copy()
        cut = len(changed) // 2
        changed.loc[cut:, ["open", "high", "low", "close"]] *= 1.05
        early = [t for t in self.result.trades if t.exit_time < changed.iloc[cut]["time"].to_pydatetime()]
        self.assertGreater(len(early), 2)
        again = analyse_backtest(
            early, self.strategy.signals, changed, self.sim._atr_values,
            "H1", self.config, 10000.0, 2.0,
        )
        for trade in early:
            before = self.analysis["tradeDetails"][trade.id]["marketConditions"]
            after = again["tradeDetails"][trade.id]["marketConditions"]
            self.assertEqual(before["volatilityRegime"], after["volatilityRegime"])
            self.assertEqual(before["marketStructure"], after["marketStructure"])


class CurrencyConvertedOptimizationTests(unittest.TestCase):
    def test_sl_tp_replay_converts_quote_pnl_at_entry_and_exit_times(self):
        start = pd.Timestamp("2025-01-06T00:00:00Z")
        rates = {
            start.to_pydatetime(): 1 / 100,
            (start + pd.Timedelta(hours=2)).to_pydatetime(): 1 / 125,
        }
        config = BacktestConfig(
            pip_size=0.01,
            pip_value_per_lot=1000,
            spread_pips=0,
            slippage_pips=0,
            commission_per_lot_per_side=0,
            quote_to_usd_rate_at=rates.get,
            quote_currency="JPY",
            conversion_symbol="USDJPY",
            conversion_operation="divide",
        )
        bar_times = pd.date_range(start, periods=2, freq="h").to_numpy()

        replayed = replay_trade_r(
            Direction.BUY,
            150.0,
            0.01,
            1.0,
            100.0,
            np.array([150.0, 150.0]),
            np.array([150.01, 150.02]),
            np.array([149.995, 149.995]),
            np.array([150.0, 150.02]),
            config,
            bar_times,
            pd.Timedelta(hours=1),
        )

        self.assertAlmostEqual(replayed, 1.6)


class EdgeCaseTests(unittest.TestCase):
    def test_no_trades_gives_empty_tabs(self):
        candles = make_candles(100)
        out = analyse_backtest([], {}, candles, np.full(100, 0.001), "H1", BacktestConfig(), 10000.0, 2.0)
        self.assertEqual(out["setupGrades"], empty_analysis()["setupGrades"])
        self.assertEqual(out["robustness"]["overallStabilityLabel"], "N/A")


if __name__ == "__main__":
    unittest.main()
