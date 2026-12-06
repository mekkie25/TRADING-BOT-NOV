"""Tests for the analysis that fills the result tabs after a backtest."""

import unittest
from datetime import timedelta

import numpy as np
import pandas as pd

from analytics.backtest_analysis import (
    _after_exit_metrics,
    _epoch_seconds,
    _excursions,
    _recommend_acs_factor,
    _split_choose_and_check,
    SL_MULTIPLES,
    TP_MULTIPLES,
    analyse_backtest,
    empty_analysis,
    replay_trade_r,
)
from broker.instrument_specs import get_instrument_spec
from engine.models import Direction, Signal, Trade
from engine.simulator import BacktestConfig, BacktestSimulator
from knowledge.operational_definitions import average_candle_sizes_by_active_days
from strategies.context import build_market_facts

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
            self.assertEqual(
                before["averageCandleSizeBucket"], after["averageCandleSizeBucket"]
            )
            self.assertEqual(before["previousDayPivotLevel"], after["previousDayPivotLevel"])
            self.assertEqual(
                before["previousDayPivotDistanceAcs"],
                after["previousDayPivotDistanceAcs"],
            )
            self.assertEqual(before["hourUtc"], after["hourUtc"])

    def test_every_trade_records_the_new_conditions_from_completed_candles(self):
        candles = self.sim.df
        for trade in self.result.trades:
            conditions = self.analysis["tradeDetails"][trade.id]["marketConditions"]
            signal_time = pd.Timestamp(trade.signal_time)
            self.assertEqual(conditions["hourUtc"], f"{signal_time.hour:02d}:00")
            self.assertIn(
                conditions["averageCandleSizeBucket"], ("Low", "Normal", "High", "Unknown")
            )
            self.assertIn(conditions["volatilityRegime"], ("Low", "Normal", "High", "Extreme", "Unknown"))
            self.assertIn(conditions["marketStructure"], ("Trending", "Ranging", "Breakout", "Unknown"))
            distance = conditions["previousDayPivotDistanceAcs"]
            if distance is not None:
                self.assertGreaterEqual(distance, 0.0)
                self.assertIsNotNone(conditions["previousDayPivotLevel"])
            # The signal candle itself is the last candle the conditions may use: growing
            # every later candle cannot change this trade's labels.
            grown = candles.copy()
            later = grown["time"] > signal_time + pd.Timedelta(hours=1)
            grown.loc[later, ["high", "low"]] *= 1.5
            again = analyse_backtest(
                [trade], self.strategy.signals, grown, self.sim._atr_values,
                "H1", self.config, 10000.0, 2.0,
            )
            for key in (
                "volatilityRegime",
                "marketStructure",
                "averageCandleSizeBucket",
                "previousDayPivotLevel",
                "previousDayPivotDistanceAcs",
                "hourUtc",
            ):
                self.assertEqual(
                    again["tradeDetails"][trade.id]["marketConditions"][key],
                    conditions[key],
                    msg=f"{trade.id}: {key}",
                )

    def test_explicit_default_analysis_settings_preserve_existing_tabs(self):
        explicit = analyse_backtest(
            self.result.trades,
            self.strategy.signals,
            self.sim.df,
            self.sim._atr_values,
            "H1",
            self.config,
            10000.0,
            2.0,
            acs_lookback_days=0,
            after_exit_candles=24,
        )
        self.assertEqual(explicit["slTpOptimizer"], self.analysis["slTpOptimizer"])
        self.assertEqual(explicit["maeMfe"], self.analysis["maeMfe"])
        for trade in self.result.trades:
            self.assertEqual(
                explicit["tradeDetails"][trade.id]["marketConditions"],
                self.analysis["tradeDetails"][trade.id]["marketConditions"],
            )


class AcsLookbackTests(unittest.TestCase):
    def test_configured_acs_lookback_does_not_use_later_candles(self):
        candles = make_candles(10)
        original_sizes = average_candle_sizes_by_active_days(candles, 1)
        changed_future = candles.copy()
        changed_future.loc[4:, "high"] += 0.001
        changed_future.loc[4:, "low"] -= 0.001
        changed_sizes = average_candle_sizes_by_active_days(changed_future, 1)
        self.assertAlmostEqual(original_sizes[3], changed_sizes[3])
        self.assertNotAlmostEqual(original_sizes[-1], changed_sizes[-1])

    def test_acs_ignores_candles_that_have_not_closed_at_signal_time(self):
        candles = make_candles(5)
        signal_time = candles["time"].iloc[2].to_pydatetime()
        facts = build_market_facts(
            candles,
            "H1",
            signal_time,
            get_instrument_spec("EURUSD"),
        )
        changed_future = candles.copy()
        changed_future.loc[2:, ["open", "high", "low", "close"]] *= 1.2
        changed_facts = build_market_facts(
            changed_future,
            "H1",
            signal_time,
            get_instrument_spec("EURUSD"),
        )
        expected = float((candles["high"].iloc[:2] - candles["low"].iloc[:2]).mean())
        self.assertAlmostEqual(facts.average_candle_size, expected)
        self.assertAlmostEqual(changed_facts.average_candle_size, expected)

    def test_default_acs_is_the_legacy_last_twenty_candle_average(self):
        candles = make_candles(30)
        signal_time = candles["time"].iloc[-1].to_pydatetime() + timedelta(hours=1)
        facts = build_market_facts(
            candles,
            "H1",
            signal_time,
            get_instrument_spec("EURUSD"),
            acs_lookback_days=0,
        )
        expected = float((candles["high"].tail(20) - candles["low"].tail(20)).mean())
        self.assertAlmostEqual(facts.average_candle_size, expected)

    def test_positive_lookback_uses_recent_active_utc_dates(self):
        candles = make_candles(48)
        signal_time = candles["time"].iloc[-1].to_pydatetime() + timedelta(hours=1)
        facts = build_market_facts(
            candles,
            "H1",
            signal_time,
            get_instrument_spec("EURUSD"),
            acs_lookback_days=1,
        )
        expected = float((candles["high"].tail(24) - candles["low"].tail(24)).mean())
        self.assertAlmostEqual(facts.average_candle_size, expected)


class HindsightAndFactorRecommendationTests(unittest.TestCase):
    def test_stop_mae_ignores_the_rest_of_the_exit_candle(self):
        trade = Trade(
            id="trade-stop",
            symbol="EURUSD",
            direction=Direction.BUY,
            entry_time=pd.Timestamp("2025-01-01T00:00:00Z").to_pydatetime(),
            entry_price=100.0,
            size_lots=1.0,
            sl_price=99.0,
            tp_price=102.0,
            exit_time=pd.Timestamp("2025-01-01T02:00:00Z").to_pydatetime(),
            exit_mid_price=99.0,
            exit_reason="stop_loss",
            entry_mid_price=100.0,
        )
        high = np.array([100.4, 101.0])
        low = np.array([99.5, 98.14])

        measured = _excursions(trade, 0, 1, high, low)

        self.assertEqual(measured["maeR"], 1.0)
        self.assertEqual(measured["mfeR"], 0.4)

    def test_stop_reversal_checks_the_next_candles_for_the_original_target(self):
        times = pd.date_range("2025-01-01T00:00:00Z", periods=5, freq="h")
        epoch = _epoch_seconds(pd.Series(times))
        trade = Trade(
            id="trade-1",
            symbol="EURUSD",
            direction=Direction.BUY,
            entry_time=times[0].to_pydatetime(),
            entry_price=1.1,
            size_lots=0.01,
            sl_price=1.099,
            tp_price=1.102,
            exit_time=times[2].to_pydatetime(),
            exit_mid_price=1.099,
            exit_reason="stop_loss",
        )
        high = np.array([1.101, 1.110, 1.100, 1.1022, 1.101])
        low = np.array([1.099, 1.098, 1.098, 1.100, 1.099])

        measured = _after_exit_metrics(
            trade,
            epoch,
            high,
            low,
            0.001,
            requested_candles=2,
            half_spread=0.00005,
            length_seconds=3600,
        )

        self.assertEqual(measured["candlesObserved"], 2)
        self.assertTrue(measured["originalTargetReachedAfterStop"])
        self.assertAlmostEqual(measured["favorableMoveAcs"], 3.2)

    def test_gap_exit_skips_the_candle_that_triggered_the_exit(self):
        times = pd.date_range("2025-01-01T00:00:00Z", periods=5, freq="h")
        epoch = _epoch_seconds(pd.Series(times))
        trade = Trade(
            id="trade-gap",
            symbol="EURUSD",
            direction=Direction.BUY,
            entry_time=times[0].to_pydatetime(),
            entry_price=1.1,
            size_lots=0.01,
            sl_price=1.099,
            tp_price=1.102,
            exit_time=times[2].to_pydatetime(),
            exit_mid_price=1.099,
            exit_reason="stop_loss_gap",
        )
        high = np.array([1.101, 1.110, 1.1022, 1.100, 1.101])
        low = np.array([1.099, 1.098, 1.098, 1.100, 1.099])

        measured = _after_exit_metrics(
            trade,
            epoch,
            high,
            low,
            0.001,
            requested_candles=2,
            half_spread=0.00005,
            length_seconds=3600,
        )

        self.assertEqual(measured["candlesObserved"], 2)
        self.assertFalse(measured["originalTargetReachedAfterStop"])

    def test_choose_and_check_period_is_seventy_thirty_by_entry_time(self):
        rows = [{"entry_ts": stamp} for stamp in reversed(range(10))]
        choose, check = _split_choose_and_check(rows)
        self.assertEqual([row["entry_ts"] for row in choose], list(range(7)))
        self.assertEqual([row["entry_ts"] for row in check], [7, 8, 9])

    def test_no_positive_check_factor_uses_no_survivor_message(self):
        positive_choose = {
            "expectancyR": 0.5,
            "netReturnPercent": 7.0,
            "winRate": 60.0,
            "profitFactor": 1.5,
            "trades": 70,
        }
        negative_check = {
            "expectancyR": -0.1,
            "netReturnPercent": -1.0,
            "winRate": 40.0,
            "profitFactor": 0.8,
            "trades": 30,
        }
        cells = [
            {
                "stopFactor": 1.0,
                "targetFactor": 2.0,
                "choose": positive_choose,
                "check": negative_check,
            }
        ]
        result = _recommend_acs_factor(cells, 100, 70, 30)
        self.assertIsNone(result["recommendation"])
        self.assertEqual(
            result["recommendationSentence"],
            "No factor survived the check period.",
        )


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
        out = analyse_backtest(
            [],
            {},
            candles,
            np.full(100, 0.001),
            "H1",
            BacktestConfig(),
            10000.0,
            2.0,
            acs_lookback_days=5,
            after_exit_candles=48,
        )
        self.assertEqual(out["setupGrades"], empty_analysis()["setupGrades"])
        self.assertEqual(out["robustness"]["overallStabilityLabel"], "N/A")
        self.assertEqual(out["acsFactorRecommendation"]["acsLookbackDays"], 5)
        self.assertEqual(out["acsFactorRecommendation"]["afterExitCandles"], 48)


if __name__ == "__main__":
    unittest.main()
