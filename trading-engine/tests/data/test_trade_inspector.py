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


if __name__ == "__main__":
    unittest.main()
