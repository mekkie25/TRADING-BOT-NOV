import unittest
from types import SimpleNamespace

from broker.ctrader_symbol_specs import build_ctrader_forex_spec
from broker.lot_sizing import calculate_lot_size


class CTraderSymbolSpecsTests(unittest.TestCase):
    def setUp(self):
        self.symbol_info = SimpleNamespace(
            symbol="EURUSD",
            base_asset_id=1,
            quote_asset_id=2,
            digits=5,
            pip_position=4,
            lot_size_cents=10000000,
            minimum_volume_cents=100000,
            volume_step_cents=100000,
            maximum_volume_cents=50000000,
            maximum_exposure_cents=None,
        )

    def test_keeps_cTrader_volume_cents_and_preserves_eurusd_sizing(self):
        instrument = build_ctrader_forex_spec(self.symbol_info, deposit_asset_id=2)
        report = calculate_lot_size(
            account_equity=10000.0,
            risk_percent=1.0,
            entry_price=1.1,
            stop_loss_price=1.09,
            instrument=instrument,
        )

        self.assertEqual(instrument.lot_size_cents, 10000000)
        self.assertEqual(instrument.minimum_volume_cents, 100000)
        self.assertEqual(instrument.volume_step_cents, 100000)
        self.assertEqual(instrument.maximum_volume_cents, 50000000)
        self.assertEqual(report.volume_units, 10000)
        self.assertEqual(report.volume_cents, 1000000)
        self.assertEqual(report.lots, 0.1)
        self.assertEqual(report.planned_loss_cash, 100.0)

    def test_refuses_unavailable_quote_to_deposit_conversion(self):
        self.symbol_info.quote_asset_id = 3

        with self.assertRaisesRegex(ValueError, "currency conversion is not connected"):
            build_ctrader_forex_spec(self.symbol_info, deposit_asset_id=2)

    def test_accepts_fractional_unit_volume_steps(self):
        self.symbol_info.symbol = "BTCUSD"
        self.symbol_info.lot_size_cents = 100
        self.symbol_info.minimum_volume_cents = 1
        self.symbol_info.volume_step_cents = 1
        self.symbol_info.maximum_volume_cents = 10000

        instrument = build_ctrader_forex_spec(
            self.symbol_info,
            deposit_asset_id=2,
        )

        self.assertEqual(instrument.lot_size_cents, 100)
        self.assertEqual(instrument.minimum_volume_cents, 1)
        self.assertEqual(instrument.volume_step_cents, 1)
        self.assertEqual(instrument.maximum_volume_cents, 10000)
        self.assertEqual(instrument.price_value_per_lot, 1.0)

    def test_refuses_missing_zero_negative_and_non_integer_volume_fields(self):
        for invalid_value in (None, 0, -1, 1.5, True):
            with self.subTest(invalid_value=invalid_value):
                self.symbol_info.minimum_volume_cents = invalid_value

                with self.assertRaisesRegex(
                    ValueError,
                    "cTrader minVolume is missing, invalid, or not a positive whole number of hundredths",
                ):
                    build_ctrader_forex_spec(self.symbol_info, deposit_asset_id=2)

    def test_hand_calculated_fractional_volume_sizing_for_supported_symbols(self):
        for symbol in ("BTCUSD", "US30", "NAS100"):
            with self.subTest(symbol=symbol):
                symbol_info = SimpleNamespace(
                    symbol=symbol,
                    base_asset_id=5,
                    quote_asset_id=15,
                    digits=1,
                    pip_position=0,
                    lot_size_cents=100,
                    minimum_volume_cents=1,
                    volume_step_cents=1,
                    maximum_volume_cents=10000,
                    maximum_exposure_cents=None,
                )
                instrument = build_ctrader_forex_spec(
                    symbol_info,
                    deposit_asset_id=15,
                )

                rounded = calculate_lot_size(
                    account_equity=57.0,
                    risk_percent=0.1,
                    entry_price=100.0,
                    stop_loss_price=99.0,
                    instrument=instrument,
                )
                self.assertEqual(rounded.lots, 0.05)
                self.assertEqual(rounded.volume_cents, 5)
                self.assertIsNone(rounded.volume_units)
                self.assertAlmostEqual(rounded.planned_loss_cash, 0.05)

                below_minimum = calculate_lot_size(
                    account_equity=5.0,
                    risk_percent=0.1,
                    entry_price=100.0,
                    stop_loss_price=99.0,
                    instrument=instrument,
                )
                self.assertEqual(below_minimum.status, "below_minimum")
                self.assertEqual(below_minimum.volume_cents, 0)
                self.assertEqual(below_minimum.lots, 0.0)
                self.assertIn("minimum volume would exceed it", below_minimum.summary)

    def test_refuses_undocumented_maximum_exposure_by_default(self):
        self.symbol_info.maximum_exposure_cents = 100000000

        with self.assertRaisesRegex(ValueError, "maxExposure limit"):
            build_ctrader_forex_spec(self.symbol_info, deposit_asset_id=2)

    def test_backtest_opt_in_ignores_max_exposure_but_keeps_volume_caps(self):
        self.symbol_info.maximum_exposure_cents = 100000000
        instrument = build_ctrader_forex_spec(
            self.symbol_info,
            deposit_asset_id=2,
            allow_undocumented_maximum_exposure_for_backtest=True,
        )
        report = calculate_lot_size(
            account_equity=1000000.0,
            risk_percent=1.0,
            entry_price=1.1,
            stop_loss_price=1.09,
            instrument=instrument,
        )

        self.assertEqual(report.volume_units, 500000)
        self.assertEqual(report.volume_cents, instrument.maximum_volume_cents)
        self.assertEqual(report.lots, 5.0)
        self.assertEqual(report.status, "capped_at_maximum")


if __name__ == "__main__":
    unittest.main()
