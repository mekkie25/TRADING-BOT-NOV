import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from fastapi import HTTPException

import api
from data import bar_store


def make_m1(start, count):
    start = pd.Timestamp(start, tz="UTC")
    rows = []
    for index in range(count):
        opened = 1.0 + index * 0.0001
        rows.append(
            {
                "time": start + pd.Timedelta(minutes=index),
                "open": opened,
                "high": opened + 0.0002,
                "low": opened - 0.0002,
                "close": opened + 0.0001,
                "volume": 1.0,
            }
        )
    return pd.DataFrame(rows, columns=bar_store.COLUMNS)


def make_asia_fade_m1(include_previous_day=True, include_sweep=False):
    start = pd.Timestamp(
        "2025-01-05 00:00" if include_previous_day else "2025-01-06 00:00",
        tz="UTC",
    )
    end = pd.Timestamp("2025-01-06 10:30", tz="UTC")
    times = pd.date_range(start, end - pd.Timedelta(minutes=1), freq="min")
    rows = []
    for candle_time in times:
        row = {
            "time": candle_time,
            "open": 1.1000,
            "high": 1.1001,
            "low": 1.0999,
            "close": 1.1000,
            "volume": 1.0,
        }
        if include_previous_day and candle_time == pd.Timestamp("2025-01-05 12:00", tz="UTC"):
            row["high"] = 1.1150
        if include_previous_day and candle_time == pd.Timestamp("2025-01-05 12:01", tz="UTC"):
            row["low"] = 1.0850
        if candle_time == pd.Timestamp("2025-01-06 01:00", tz="UTC"):
            row["high"] = 1.1050
        if candle_time == pd.Timestamp("2025-01-06 02:00", tz="UTC"):
            row["low"] = 1.0950
        if include_sweep and candle_time == pd.Timestamp("2025-01-06 10:00", tz="UTC"):
            row["high"] = 1.1052
        rows.append(row)
    return pd.DataFrame(rows, columns=bar_store.COLUMNS)


class TradeInspectorCandleRouteTests(unittest.TestCase):
    def setUp(self):
        self._folder = tempfile.TemporaryDirectory()
        self.store = Path(self._folder.name)
        self._store_patch = patch.object(bar_store, "STORE_DIR", self.store)
        self._store_patch.start()
        self.backtest_id = "inspector-test"
        self.trade_id = "trade-1"
        api.BACKTESTS[self.backtest_id] = {
            "id": self.backtest_id,
            "config": {"timeframe": "M5"},
            "trades": [
                {
                    "id": self.trade_id,
                    "pair": "EURUSD",
                    "openedAt": "2025-01-06T12:00:00+00:00",
                    "closedAt": "2025-01-06T12:30:00+00:00",
                }
            ],
        }

    def tearDown(self):
        api.BACKTESTS.pop(self.backtest_id, None)
        self._store_patch.stop()
        self._folder.cleanup()

    def configure_asia_fade_trade(self):
        result = api.BACKTESTS[self.backtest_id]
        result["config"].update(
            {
                "strategyId": "asia_fade",
                "variant": "sweep_reclaim",
                "parameters": {},
            }
        )
        result["trades"][0].update(
            {
                "strategyId": "asia_fade",
                "direction": "SELL",
                "openedAt": "2025-01-06T10:05:00+00:00",
                "closedAt": "2025-01-06T10:30:00+00:00",
                "signalTime": "2025-01-06T10:05:00+00:00",
            }
        )

    def test_returns_timeframe_candles_around_the_trade(self):
        bar_store.merge_m1("EURUSD", make_m1("2025-01-06 07:00", 600), store_dir=self.store)

        response = api.get_backtest_trade_candles(self.backtest_id, self.trade_id)

        self.assertEqual(response["tradeId"], self.trade_id)
        self.assertEqual(response["pair"], "EURUSD")
        self.assertEqual(response["timeframe"], "M5")
        self.assertEqual(
            response["candles"][0]["time"],
            "2025-01-06T08:40:00+00:00",
        )
        self.assertEqual(
            response["candles"][-1]["time"],
            "2025-01-06T14:10:00+00:00",
        )
        self.assertEqual(len(response["candles"]), 67)
        self.assertEqual(response["candles"][0]["volume"], 5.0)

    def test_missing_stored_candles_returns_a_clear_not_found_error(self):
        with self.assertRaises(HTTPException) as error:
            api.get_backtest_trade_candles(self.backtest_id, self.trade_id)

        self.assertEqual(error.exception.status_code, 404)
        self.assertIn("No stored 1-minute candle data", error.exception.detail)

    def test_unknown_trade_returns_not_found(self):
        with self.assertRaises(HTTPException) as error:
            api.get_backtest_trade_candles(self.backtest_id, "missing-trade")

        self.assertEqual(error.exception.status_code, 404)

    def test_returns_strategy_key_levels_and_sweep_markers(self):
        self.configure_asia_fade_trade()
        bar_store.merge_m1(
            "EURUSD",
            make_asia_fade_m1(include_previous_day=True, include_sweep=True),
            store_dir=self.store,
        )

        response = api.get_backtest_trade_candles(self.backtest_id, self.trade_id)

        levels = {level["id"]: level["price"] for level in response["keyLevels"]}
        self.assertAlmostEqual(levels["asia_high"], 1.1050)
        self.assertAlmostEqual(levels["asia_low"], 1.0950)
        self.assertAlmostEqual(levels["previous_day_high"], 1.1150)
        self.assertAlmostEqual(levels["previous_day_low"], 1.0850)
        self.assertAlmostEqual(levels["previous_day_equilibrium"], 1.1000)
        self.assertEqual(response["asiaRange"], {"high": 1.1050, "low": 1.0950})
        self.assertEqual(response["missingLevels"], [])
        self.assertEqual(len(response["sweepMarkers"]), 1)
        self.assertEqual(response["sweepMarkers"][0]["boundary"], "asia_high")
        self.assertEqual(
            response["sweepMarkers"][0]["sweepTime"],
            "2025-01-06T10:00:00+00:00",
        )
        self.assertIsNone(response["sweepNote"])

    def test_reports_when_no_sweep_was_found_before_entry(self):
        self.configure_asia_fade_trade()
        bar_store.merge_m1(
            "EURUSD",
            make_asia_fade_m1(include_previous_day=True, include_sweep=False),
            store_dir=self.store,
        )

        response = api.get_backtest_trade_candles(self.backtest_id, self.trade_id)

        self.assertEqual(response["sweepMarkers"], [])
        self.assertEqual(
            response["sweepNote"],
            "No sweep of the Asia high or low was found before this entry.",
        )

    def test_missing_previous_day_levels_are_skipped_without_error(self):
        self.configure_asia_fade_trade()
        bar_store.merge_m1(
            "EURUSD",
            make_asia_fade_m1(include_previous_day=False, include_sweep=False),
            store_dir=self.store,
        )

        response = api.get_backtest_trade_candles(self.backtest_id, self.trade_id)

        level_ids = {level["id"] for level in response["keyLevels"]}
        self.assertIn("asia_high", level_ids)
        self.assertIn("asia_low", level_ids)
        self.assertNotIn("previous_day_high", level_ids)
        self.assertNotIn("previous_day_low", level_ids)
        self.assertNotIn("previous_day_equilibrium", level_ids)
        self.assertEqual(
            response["missingLevels"],
            [
                "Previous-day high",
                "Previous-day low",
                "Previous-day equilibrium",
            ],
        )


if __name__ == "__main__":
    unittest.main()
