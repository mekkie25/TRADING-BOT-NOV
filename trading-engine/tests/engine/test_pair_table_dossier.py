import unittest

from research.pair_table import DEFAULT_PAIR_TABLE, pairs_for_strategy

FOREX = {"EURUSD", "GBPUSD", "USDJPY"}
ALL_EIGHT = ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD", "DAX", "US30", "NAS100"]


class DossierPairTableTests(unittest.TestCase):
    def test_no_strategy_is_given_a_forex_pair(self):
        for strategy, pairs in DEFAULT_PAIR_TABLE.items():
            self.assertFalse(FOREX & set(pairs), strategy)

    def test_designed_mode_never_returns_forex_even_when_all_eight_are_offered(self):
        for strategy in DEFAULT_PAIR_TABLE:
            chosen = pairs_for_strategy(strategy, DEFAULT_PAIR_TABLE, ALL_EIGHT)
            self.assertFalse(FOREX & set(chosen), strategy)

    def test_513_keeps_nas100_dax_and_bitcoin(self):
        self.assertEqual(
            sorted(pairs_for_strategy("five_thirteen", DEFAULT_PAIR_TABLE, ALL_EIGHT)),
            ["BTCUSD", "DAX", "NAS100"],
        )

    def test_gold_only_strategies_stay_gold_only(self):
        for strategy in ("grids", "oes", "first_pullback"):
            self.assertEqual(pairs_for_strategy(strategy, DEFAULT_PAIR_TABLE, ALL_EIGHT), ["XAUUSD"])


if __name__ == "__main__":
    unittest.main()
