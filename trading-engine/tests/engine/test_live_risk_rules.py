"""Tests for the live risk rules inside the backtest simulator."""

import unittest
from unittest.mock import patch

import pandas as pd

from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, BacktestSimulator
from risk_management import RiskLimits


def make_candles(count: int = 40) -> pd.DataFrame:
    times = pd.date_range("2026-01-05 00:00", periods=count, freq="5min", tz="UTC")
    mid = 1.1000
    return pd.DataFrame(
        {
            "time": times,
            "open": mid,
            "high": mid + 0.0005,
            "low": mid - 0.0005,
            "close": mid,
        }
    )


class AlwaysBuy:
    """Signals a buy on every candle. With a flat range the stop is hit immediately."""

    name = "always_buy"
    timeframe = "M5"
    symbols = ["EURUSD"]
    needs_candles = True

    def on_bar(self, ctx):
        return Signal(
            direction=Direction.BUY,
            sl_atr_multiple=0.5,
            tp_atr_multiple=3.0,
            max_spread_pips=5.0,
        )


def config(apply_live_risk_rules: bool) -> BacktestConfig:
    return BacktestConfig(
        spread_pips=0.0,
        slippage_pips=0.0,
        commission_per_lot_per_side=0.0,
        exit_mode="atr_comparison",
        apply_live_risk_rules=apply_live_risk_rules,
    )


def run_simulator(apply_live_risk_rules: bool, starting_balance: float = 10_000.0):
    simulator = BacktestSimulator(
        df=make_candles(),
        strategy=AlwaysBuy(),
        starting_balance=starting_balance,
        risk_percent=2.0,
        symbol="EURUSD",
        config=config(apply_live_risk_rules),
    )
    return simulator.run()


class LiveRiskRuleTests(unittest.TestCase):
    def test_at_most_two_trades_per_day(self):
        result = run_simulator(True)
        self.assertEqual(result.total_trades, 2)
        reasons = [skip["reason"] for skip in result.skipped_signals]
        self.assertIn("max_daily_trades_reached", reasons)
        skip = next(s for s in result.skipped_signals if s["reason"] == "max_daily_trades_reached")
        self.assertIn("maximum is 2", skip["message"])

    def test_balance_tier_sets_risk_instead_of_the_run_setting(self):
        tiered = run_simulator(True)
        fixed = run_simulator(False)
        tiered_risk = tiered.trades[0].risk_cash
        fixed_risk = fixed.trades[0].risk_cash
        self.assertLessEqual(tiered_risk, 100.01)
        self.assertGreater(tiered_risk, 0)
        self.assertGreater(fixed_risk, 150)
        self.assertLessEqual(fixed_risk, 200.01)

    def test_daily_loss_stop_blocks_the_next_trade(self):
        limits = RiskLimits(
            max_risk_per_trade_percent=1.0,
            max_daily_loss_percent=1.5,
            max_daily_trades=2,
            max_open_positions=1,
        )
        with patch("engine.simulator.limits_for_balance", return_value=limits):
            result = run_simulator(True)
        self.assertEqual(result.total_trades, 1)
        reasons = [skip["reason"] for skip in result.skipped_signals]
        self.assertIn("daily_loss_stop", reasons)

    def test_rules_off_allows_more_than_two_trades_a_day(self):
        result = run_simulator(False)
        self.assertGreater(result.total_trades, 2)
        reasons = [skip["reason"] for skip in result.skipped_signals]
        self.assertNotIn("max_daily_trades_reached", reasons)
        self.assertNotIn("daily_loss_stop", reasons)


if __name__ == "__main__":
    unittest.main()
