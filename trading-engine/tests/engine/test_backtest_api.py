import unittest
from types import SimpleNamespace
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pandas as pd

import api
from data.live_feed import BrokerSymbolDiagnostic, LiveCTraderFeed


class BacktestResultEndpointTests(unittest.TestCase):
    def test_compact_chart_keeps_endpoints_and_extremes_without_changing_saved_data(self):
        for kind, equity_key in (("single", "equity"), ("pooled", "equityIndex")):
            with self.subTest(kind=kind):
                points = [{"date": index, equity_key: 100, "drawdownPercent": 0} for index in range(3000)]
                points[1453][equity_key] = 190
                points[1454][equity_key] = 50
                points[1455]["drawdownPercent"] = -75
                saved = {"kind": kind, "overview": {"equityCurve": points}, "trades": [{"id": "trade-1"}]}

                with patch.object(api, "_get_backtest", return_value=saved):
                    compact = api.get_backtest_result("saved", compactChart=True)
                    full = api.get_backtest_result("saved")

                chart = compact["overview"]["equityCurve"]
                self.assertLessEqual(len(chart), 1000)
                self.assertEqual([point["date"] for point in chart], sorted(point["date"] for point in chart))
                for index in (0, 1453, 1454, 1455, len(points) - 1):
                    self.assertIn(points[index], chart)
                self.assertIs(full["overview"]["equityCurve"], points)
                self.assertEqual(compact["trades"], saved["trades"])

    def test_missing_result_returns_not_found(self):
        with patch.object(api, "_get_backtest", return_value=None):
            with self.assertRaises(HTTPException) as error:
                api.get_backtest_result("missing", compactChart=True)
        self.assertEqual(error.exception.status_code, 404)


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


class BacktestExitReviewTests(unittest.TestCase):
    @staticmethod
    def trade(reason="stop_loss", direction="BUY"):
        short = direction == "SELL"
        return {
            "id": "trade-1",
            "pair": "US30",
            "direction": direction,
            "entryPrice": 100.0,
            "stopLoss": 110.0 if short else 90.0,
            "takeProfit": 80.0 if short else 120.0,
            "openedAt": "2026-04-01T12:00:00Z",
            "closedAt": "2026-04-01T12:05:00Z",
            "exitReason": reason,
        }

    @staticmethod
    def candles(rows):
        start = pd.Timestamp("2026-04-01T12:00:00Z")
        return pd.DataFrame(
            [(start + pd.Timedelta(minutes=minute), opening, high, low)
             for minute, opening, high, low in rows],
            columns=["time", "open", "high", "low"],
        )

    def test_long_target_extension_stops_at_entry_and_flags_same_minute_order(self):
        trade = self.trade("take_profit")
        candles = self.candles([
            (0, 100, 111, 96), (1, 111, 112, 98), (2, 109, 118, 108),
            (3, 118, 121, 92), (4, 121, 135, 95),
            (5, 121, 126, 120), (6, 125, 135, 120), (7, 132, 140, 99),
            (8, 133, 160, 131),
        ])
        point, = api.analyse_exit_review([trade], candles, 0.5, 300, 60)
        self.assertEqual(point["beforeExitMove"], {"price": 4.5, "r": 0.45})
        self.assertEqual(point["moveBeyondExit"], {"price": 14.5, "r": 1.45})
        self.assertEqual(point["moveMinute"], 2)
        self.assertEqual(point["barrierMinute"], 3)
        self.assertEqual(point["status"], "ambiguous")
        self.assertEqual(api.summarize_exit_review([point])["targetExtension"]["count"], 0)

    def test_short_stop_uses_ask_and_measures_overshoot_before_recovery(self):
        trade = self.trade(direction="SELL")
        candles = self.candles([
            (0, 100, 101, 90), (1, 90, 96, 80), (2, 96, 104, 94),
            (3, 104, 110, 84), (4, 101, 125, 79),
            (5, 112, 113, 90), (6, 91, 108, 85), (7, 79, 155, 78),
        ])
        point, = api.analyse_exit_review([trade], candles, 0.5, 300, 60)
        self.assertEqual(point["beforeExitMove"], {"price": 0.5, "r": 0.05})
        self.assertTrue(point["beforeExitComplete"])
        self.assertEqual(point["moveBeyondExit"], {"price": 3.5, "r": 0.35})
        self.assertEqual(point["barrierMinute"], 2)
        self.assertEqual(point["status"], "barrier")
        summary = api.summarize_exit_review([point])
        self.assertEqual(summary["stopsRecovered"], 1)
        self.assertEqual(summary["recoveredStopOvershoot"]["medianR"], 0.35)

    def test_saved_http_route_uses_clock_cutoff_and_accepts_longer_window(self):
        saved = {
            "config": {"timeframe": "M5", "costs": {"spreadPips": 0}},
            "trades": [self.trade("stop_loss_gap")],
        }
        rows = [(minute, 90, 95, 87) for minute in range(5, 65)]
        candles = self.candles([*rows, (65, 90, 121, 88)])
        client = TestClient(api.app)
        with (
            patch.object(api, "_get_backtest", return_value=saved),
            patch.object(api.bar_store, "store_path") as store_path,
            patch.object(api.pd, "read_parquet", return_value=candles) as read,
        ):
            store_path.return_value.is_file.return_value = True
            short = client.get("/api/backtests/saved/exit-review")
            long = client.get("/api/backtests/saved/exit-review?windowMinutes=120&tradeId=trade-1")
            invalid = client.get("/api/backtests/saved/exit-review?windowMinutes=55")
        self.assertEqual(short.status_code, 200)
        point, = short.json()["trades"]
        self.assertEqual(point["status"], "window")
        self.assertIsNone(point["barrierMinute"])
        self.assertEqual(point["minutesObserved"], 60)
        self.assertEqual(point["moveBeyondExit"]["price"], 3.0)
        self.assertEqual(long.status_code, 200)
        self.assertEqual(long.json()["trades"][0]["barrierMinute"], 61)
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(read.call_args_list[0].kwargs["filters"][1][2].isoformat(), "2026-04-01T13:05:00+00:00")
        self.assertNotIn("afterExitAnalysis", saved)

    def test_missing_minute_ends_observation_before_later_target(self):
        candles = self.candles([(5, 89, 91, 85), (7, 90, 121, 89)])
        trade = self.trade("stop_loss_gap")
        point, = api.analyse_exit_review([trade], candles, 0, 300, 60)
        self.assertEqual(point["status"], "gap")
        self.assertIsNone(point["barrierMinute"])
        self.assertEqual(point["minutesObserved"], 1)
        self.assertEqual(api.summarize_exit_review([point])["stopsCheckedForRecovery"], 0)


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

    def test_missing_costs_use_the_instrument_defaults(self):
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
            maximum_exposure_cents=None,
        )
        request = SimpleNamespace(
            strategyId="asia_fade",
            costs=SimpleNamespace(
                spreadPips=None,
                commissionPerLot=None,
                slippagePips=None,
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
            config, _ = api._simulator_config(request, "EURUSD")

        self.assertAlmostEqual(config.spread_pips, 1.0)
        self.assertAlmostEqual(config.commission_per_lot_per_side, 3.5)
        self.assertAlmostEqual(config.slippage_pips, 0.2)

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
            base_asset_id=9,
            quote_asset_id=1,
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
        eurusd_info = SimpleNamespace(
            symbol="EURUSD",
            base_asset_id=1,
            quote_asset_id=2,
        )
        feeds = {
            "DAX": SimpleNamespace(get_symbol_info=lambda: symbol_info),
            "EURUSD": SimpleNamespace(get_symbol_info=lambda: eurusd_info),
        }
        conversion_candles = pd.DataFrame(
            {
                "time": pd.to_datetime(["2025-01-06T11:59:00Z"], utc=True),
                "close": [1.08],
            }
        )

        with (
            patch.object(api, "_feed_for", side_effect=lambda name: feeds[name]),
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

    def test_usd_quote_run_requires_the_live_eurusd_quote_asset_id(self):
        btc_info = SimpleNamespace(
            symbol="BTCUSD",
            base_asset_id=7,
            quote_asset_id=15,
            digits=1,
            pip_position=0,
            lot_size_cents=100,
            minimum_volume_cents=1,
            volume_step_cents=1,
            maximum_volume_cents=10000,
            maximum_exposure_cents=None,
        )
        eurusd_info = SimpleNamespace(base_asset_id=5, quote_asset_id=15)
        feeds = {
            "BTCUSD": SimpleNamespace(get_symbol_info=lambda: btc_info),
            "EURUSD": SimpleNamespace(get_symbol_info=lambda: eurusd_info),
        }
        request = SimpleNamespace(
            strategyId="asia_fade",
            costs=SimpleNamespace(
                spreadPips=1.0,
                commissionPerLot=7.0,
                slippagePips=0.0,
            ),
            exitMode="strategy",
        )

        with (
            patch.object(api, "_feed_for", side_effect=lambda name: feeds[name]),
            patch.object(
                api.live_feed_manager,
                "get_account_facts",
                return_value={"depositAssetId": 15},
            ),
        ):
            config, _ = api._simulator_config(request, "BTCUSD")

        self.assertEqual(config.quote_currency, "USD")
        self.assertEqual(config.minimum_lots, 0.01)
        self.assertEqual(config.lot_step, 0.01)
        self.assertEqual(config.maximum_lots, 100.0)

    def test_quote_asset_mismatch_is_refused_against_live_eurusd_ids(self):
        btc_info = SimpleNamespace(symbol="BTCUSD", quote_asset_id=99)
        eurusd_info = SimpleNamespace(base_asset_id=5, quote_asset_id=15)

        with patch.object(
            api,
            "_feed_for",
            side_effect=lambda name: SimpleNamespace(
                get_symbol_info=lambda: btc_info if name == "BTCUSD" else eurusd_info
            ),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "BTCUSD.*quote asset ID 99 does not match the live EURUSD quote asset ID 15",
            ):
                api._validate_backtest_currency_asset_ids("BTCUSD", btc_info, 15)

    def test_dax_quote_asset_must_match_live_eurusd_base_asset_id(self):
        dax_info = SimpleNamespace(symbol="DAX", quote_asset_id=15)
        eurusd_info = SimpleNamespace(base_asset_id=5, quote_asset_id=15)

        with patch.object(
            api,
            "_feed_for",
            return_value=SimpleNamespace(get_symbol_info=lambda: eurusd_info),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "DAX.*quote asset ID 15 does not match the live EURUSD base asset ID 5",
            ):
                api._validate_backtest_currency_asset_ids("DAX", dax_info, 15)

    def test_missing_live_eurusd_asset_ids_refuse_the_run(self):
        btc_info = SimpleNamespace(symbol="BTCUSD", quote_asset_id=15)

        with patch.object(
            api,
            "_feed_for",
            return_value=SimpleNamespace(get_symbol_info=lambda: None),
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Cannot safely run BTCUSD: live EURUSD base and quote asset IDs are not available",
            ):
                api._validate_backtest_currency_asset_ids("BTCUSD", btc_info, 15)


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


class BacktestSymbolDiagnosticTests(unittest.TestCase):
    def test_live_feed_diagnostic_keeps_the_broker_alias_returned_for_dax(self):
        class FakeSymbol:
            def __init__(self, **fields):
                self.__dict__.update(fields)
                self._fields = set(fields)

            def HasField(self, name):
                return name in self._fields

        diagnostics = []
        feed = object.__new__(LiveCTraderFeed)
        feed.symbol_name = "DAX"
        feed._parent = object()
        feed._children = []
        feed._unavailable = False
        feed._matched_symbol_name = None
        feed.symbol_id = None
        feed._base_asset_id = None
        feed._quote_asset_id = None
        feed.account_id = 123
        feed.on_symbol_diagnostic = diagnostics.append
        feed.on_symbol_info = None
        feed._request_symbol_details = lambda client: None
        feed._subscribe = lambda client: None

        listed_symbol = FakeSymbol(
            symbolName="GER40",
            symbolId=7,
            baseAssetId=1,
            quoteAssetId=2,
        )
        feed._on_symbols_list(None, SimpleNamespace(symbol=[listed_symbol]))

        returned_symbol = FakeSymbol(
            symbolName="GER40",
            symbolId=7,
            digits=1,
            pipPosition=0,
            lotSize=1000000,
            minVolume=100000,
            stepVolume=100000,
            maxVolume=50000000,
        )
        feed._on_symbol_details(
            SimpleNamespace(ctidTraderAccountId=123, symbol=[returned_symbol])
        )

        self.assertGreaterEqual(len(diagnostics), 2)
        self.assertEqual(diagnostics[-1].canonical_symbol, "DAX")
        self.assertEqual(diagnostics[-1].broker_symbol_name, "GER40")
        self.assertEqual(diagnostics[-1].min_volume, 100000)

    def test_symbol_check_reports_raw_specs_and_the_matched_dax_alias(self):
        returned = {}
        for index, symbol in enumerate(
            ("EURUSD", "BTCUSD", "US30", "NAS100", "DAX"),
            start=1,
        ):
            returned[symbol] = BrokerSymbolDiagnostic(
                canonical_symbol=symbol,
                broker_symbol_name="GER40" if symbol == "DAX" else symbol,
                symbol_id=index,
                lot_size=10000000,
                min_volume=100000,
                step_volume=50000,
                max_volume=50000000,
                pip_position=1,
                base_asset_id=5 if symbol == "EURUSD" else 7,
                quote_asset_id=5 if symbol == "DAX" else 15,
                quote_currency=None,
                missing_fields=(
                    "quote currency name (cTrader supplied quoteAssetId only)",
                ),
                observed_at="2026-12-02T09:00:00+00:00",
            )

        waited_for = []

        def manager_for(symbol):
            diagnostic = returned[symbol]
            return SimpleNamespace(
                wait_for_symbol_info=lambda seconds: waited_for.append(
                    (symbol, seconds)
                ),
                get_snapshot=lambda: {
                    "connectionState": "Connected",
                    "message": f"Receiving {symbol} data.",
                },
                get_symbol_diagnostic=lambda: diagnostic,
            )

        with patch.object(
            api.live_feed_hub,
            "get",
            side_effect=manager_for,
        ):
            result = api.get_backtest_symbol_check()

        self.assertTrue(result["readOnly"])
        self.assertEqual(
            [row["instrument"] for row in result["instruments"]],
            ["EURUSD", "BTCUSD", "US30", "NAS100", "DAX"],
        )
        dax = result["instruments"][-1]
        self.assertEqual(dax["brokerSymbolName"], "GER40")
        self.assertEqual(dax["matchedAlias"], "GER40")
        self.assertEqual(
            dax["daxAliasCandidates"],
            ["GER40", "DE40", "DE30", "GER30", "DAX40"],
        )
        self.assertEqual(dax["minVolume"], 100000)
        self.assertEqual(dax["volumeUnitsFromCents"]["minVolume"], 1000.0)
        self.assertEqual(dax["baseAssetId"], 7)
        self.assertEqual(dax["quoteAssetId"], 5)
        self.assertIsNone(dax["quoteCurrency"])
        self.assertTrue(dax["missingFields"])
        self.assertEqual(waited_for, [("DAX", api.DAX_SPEC_WAIT_SECONDS)])

    def test_symbol_check_explains_when_no_live_symbol_reply_is_available(self):
        manager = SimpleNamespace(
            wait_for_symbol_info=lambda _seconds: None,
            get_snapshot=lambda: {
                "connectionState": "Disconnected",
                "message": "The cTrader feed has not started.",
            },
            get_symbol_diagnostic=lambda: None,
        )

        with patch.object(api.live_feed_hub, "get", return_value=manager):
            result = api.get_backtest_symbol_check()

        self.assertTrue(
            all(
                "cTrader symbol details have not been received" in row["missingFields"]
                for row in result["instruments"]
            )
        )
        self.assertTrue(
            all(
                row["connectionState"] == "Disconnected"
                for row in result["instruments"]
            )
        )


if __name__ == "__main__":
    unittest.main()
