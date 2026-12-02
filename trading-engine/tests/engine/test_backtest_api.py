import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException
import pandas as pd

import api


class BacktestDeleteEndpointTests(unittest.TestCase):
    def test_delete_route_removes_a_saved_backtest(self):
        backtest_id = f"delete-test-{uuid4()}"
        api.BACKTESTS[backtest_id] = {"id": backtest_id}
        try:
            response = api.delete_backtest(backtest_id)

            self.assertEqual(response, {"deleted": True, "id": backtest_id})
            self.assertNotIn(backtest_id, api.BACKTESTS)
            self.assertTrue(
                any(
                    route.path == "/api/backtests/{backtest_id}"
                    and "DELETE" in route.methods
                    for route in api.app.routes
                )
            )
        finally:
            api.BACKTESTS.pop(backtest_id, None)

    def test_delete_unknown_backtest_returns_not_found(self):
        with self.assertRaises(HTTPException) as error:
            api.delete_backtest(f"missing-{uuid4()}")

        self.assertEqual(error.exception.status_code, 404)


class BacktestSizingConfigTests(unittest.TestCase):
    def test_backtest_ignores_max_exposure_and_returns_a_visible_warning(self):
        symbol_info = SimpleNamespace(
            symbol="EURUSD",
            base_asset_id=1,
            quote_asset_id=2,
            digits=5,
            pip_position=4,
            lot_size_cents=10000000,
            minimum_volume_cents=100000,
            volume_step_cents=100000,
            maximum_volume_cents=50000000,
            maximum_exposure_cents=100000000,
        )
        request = SimpleNamespace(
            strategyId="asia_fade",
            costs=SimpleNamespace(
                spreadPips=1.0,
                commissionPerLot=7.0,
                slippagePips=0.0,
            ),
            exitMode="strategy",
        )
        feed = SimpleNamespace(get_symbol_info=lambda: symbol_info)

        with (
            patch.object(api, "_feed_for", return_value=feed),
            patch.object(
                api.live_feed_manager,
                "get_account_facts",
                return_value={"depositAssetId": 2},
            ),
        ):
            config, note = api._simulator_config(request, "EURUSD")

        self.assertEqual(config.maximum_lots, 5.0)
        self.assertEqual(config.quote_currency, "USD")
        self.assertIsNone(config.quote_to_usd_rate_at)
        self.assertEqual(
            note,
            "The broker's maxExposure limit was NOT applied in this backtest "
            "because its unit is not documented. Sizes were limited by "
            "maxVolume and the risk rules only.",
        )

    def test_missing_broker_contract_size_is_a_clear_refusal(self):
        symbol_info = SimpleNamespace(
            symbol="XAUUSD",
            base_asset_id=1,
            quote_asset_id=2,
            digits=2,
            pip_position=1,
            lot_size_cents=0,
            minimum_volume_cents=100000,
            volume_step_cents=100000,
            maximum_volume_cents=50000000,
            maximum_exposure_cents=None,
        )
        request = SimpleNamespace(
            strategyId="asia_fade",
            costs=SimpleNamespace(
                spreadPips=1.0,
                commissionPerLot=7.0,
                slippagePips=0.0,
            ),
            exitMode="strategy",
        )
        feed = SimpleNamespace(get_symbol_info=lambda: symbol_info)

        with (
            patch.object(api, "_feed_for", return_value=feed),
            patch.object(
                api.live_feed_manager,
                "get_account_facts",
                return_value={"depositAssetId": 2},
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Cannot safely calculate XAUUSD.*cTrader lotSize is missing",
            ):
                api._simulator_config(request, "XAUUSD")

    def test_dax_backtest_uses_stored_eurusd_conversion_candles(self):
        symbol_info = SimpleNamespace(
            symbol="DAX",
            base_asset_id=1,
            quote_asset_id=3,
            digits=1,
            pip_position=0,
            lot_size_cents=1000000,
            minimum_volume_cents=100000,
            volume_step_cents=100000,
            maximum_volume_cents=50000000,
            maximum_exposure_cents=None,
        )
        request = SimpleNamespace(
            strategyId="asia_fade",
            costs=SimpleNamespace(
                spreadPips=1.0,
                commissionPerLot=7.0,
                slippagePips=0.0,
            ),
            exitMode="strategy",
        )
        feed = SimpleNamespace(get_symbol_info=lambda: symbol_info)
        conversion_candles = pd.DataFrame(
            {
                "time": pd.to_datetime(["2025-01-06T11:59:00Z"], utc=True),
                "close": [1.08],
            }
        )

        with (
            patch.object(api, "_feed_for", return_value=feed),
            patch.object(
                api.live_feed_manager,
                "get_account_facts",
                return_value={"depositAssetId": 2},
            ),
            patch.object(
                api.bar_store,
                "load_m1",
                return_value=conversion_candles,
            ) as load_m1,
        ):
            config, _ = api._simulator_config(request, "DAX")

        load_m1.assert_called_once_with("EURUSD")
        self.assertEqual(config.quote_currency, "EUR")
        self.assertEqual(config.conversion_symbol, "EURUSD")
        self.assertAlmostEqual(
            config.quote_to_usd_rate_at(
                pd.Timestamp("2025-01-06T12:00:00Z").to_pydatetime()
            ),
            1.08,
        )


class BacktestCurrencyConversionTests(unittest.TestCase):
    def test_usd_quote_instrument_does_not_add_a_conversion(self):
        rate, details = api._build_usd_conversion_rate_lookup("EURUSD")

        self.assertIsNone(rate)
        self.assertIsNone(details)

    def test_usdjpy_uses_only_completed_m1_closes_and_divides(self):
        candles = pd.DataFrame(
            {
                "time": pd.to_datetime(
                    ["2025-01-06T12:00:00Z", "2025-01-06T12:01:00Z"],
                    utc=True,
                ),
                "close": [150.0, 151.0],
            }
        )
        rate, details = api._build_usd_conversion_rate_lookup("USDJPY", candles)

        self.assertEqual(details["operation"], "divide")
        self.assertIsNone(rate(pd.Timestamp("2025-01-06T12:00:59Z").to_pydatetime()))
        self.assertAlmostEqual(
            rate(pd.Timestamp("2025-01-06T12:01:00Z").to_pydatetime()),
            1 / 150,
        )
        self.assertAlmostEqual(
            rate(pd.Timestamp("2025-01-06T12:02:00Z").to_pydatetime()),
            1 / 151,
        )


if __name__ == "__main__":
    unittest.main()
