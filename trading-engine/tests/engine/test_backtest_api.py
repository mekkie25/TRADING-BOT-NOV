import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException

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
        self.assertEqual(
            note,
            "The broker's maxExposure limit was NOT applied in this backtest "
            "because its unit is not documented. Sizes were limited by "
            "maxVolume and the risk rules only.",
        )


if __name__ == "__main__":
    unittest.main()
