"""Tests for per-instrument default costs and manual overrides."""

import unittest

from broker.costs import DEFAULT_COSTS, resolve_costs


class DefaultCostTests(unittest.TestCase):
    def test_each_instrument_uses_its_own_pip_size(self):
        cases = {
            "EURUSD": (0.0001, 1.0, 0.2, 3.5),
            "GBPUSD": (0.0001, 1.2, 0.3, 3.5),
            "USDJPY": (0.01, 1.0, 0.2, 3.5),
            "XAUUSD": (0.1, 3.0, 1.0, 3.5),
            "BTCUSD": (0.1, 200.0, 50.0, 0.0),
            "US30": (0.01, 200.0, 50.0, 0.0),
            "NAS100": (0.01, 150.0, 50.0, 0.0),
        }
        for symbol, (pip_size, spread, slippage, commission) in cases.items():
            with self.subTest(symbol=symbol):
                costs = resolve_costs(symbol, pip_size)
                self.assertAlmostEqual(costs.spread_pips, spread)
                self.assertAlmostEqual(costs.slippage_pips, slippage)
                self.assertAlmostEqual(costs.commission_per_lot_per_side, commission)

    def test_dax_defaults_follow_the_broker_pip_size(self):
        with_ten_cent_pip = resolve_costs("DAX", 0.1)
        with_one_point_pip = resolve_costs("DAX", 1.0)
        self.assertAlmostEqual(with_ten_cent_pip.spread_pips, 20.0)
        self.assertAlmostEqual(with_one_point_pip.spread_pips, 2.0)
        self.assertAlmostEqual(with_ten_cent_pip.slippage_pips, 5.0)
        self.assertAlmostEqual(with_one_point_pip.slippage_pips, 0.5)

    def test_manual_override_keeps_the_other_defaults(self):
        costs = resolve_costs("XAUUSD", 0.1, spread_pips=2.0)
        self.assertAlmostEqual(costs.spread_pips, 2.0)
        self.assertAlmostEqual(costs.slippage_pips, 1.0)
        self.assertAlmostEqual(costs.commission_per_lot_per_side, 3.5)

    def test_every_configured_default_is_non_negative(self):
        for symbol, defaults in DEFAULT_COSTS.items():
            with self.subTest(symbol=symbol):
                self.assertGreater(defaults.spread_price, 0)
                self.assertGreaterEqual(defaults.slippage_price, 0)
                self.assertGreaterEqual(defaults.commission_per_lot_per_side, 0)

    def test_unknown_instrument_refuses_to_guess(self):
        with self.assertRaises(ValueError):
            resolve_costs("UNKNOWN", 0.0001)

    def test_bad_pip_size_is_rejected(self):
        with self.assertRaises(ValueError):
            resolve_costs("EURUSD", 0)


if __name__ == "__main__":
    unittest.main()
