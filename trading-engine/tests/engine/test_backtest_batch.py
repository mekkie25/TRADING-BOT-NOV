"""Focused tests for sequential multi-instrument backtests and pooled exports."""

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

import api
from analytics.backtest_analysis import (
    ACS_TARGET_FACTORS,
    ACS_STOP_FACTORS,
    SL_MULTIPLES,
    TP_MULTIPLES,
    analyse_pooled_inputs,
)


class BatchBacktestTests(unittest.TestCase):
    def setUp(self):
        self.started_at = datetime(2026, 12, 3, tzinfo=timezone.utc)
        self.request = api.RunAllBacktestsRequest(
            strategyId="asia_fade",
            pairs=["EURUSD"],
            timeframe="H1",
            historyLength="1y",
            startingBalance=10000,
            currency="USD",
            riskPerTradePercent=2,
            useStoredData=True,
        )

    def test_batch_continues_after_one_instrument_fails_and_records_reason(self):
        job = {
            "jobId": "batch-test",
            "status": "running",
            "progressPercent": 0,
            "currentStep": "",
        }
        saved_ids = []

        def load_candles(request, symbol, current_job, **kwargs):
            if symbol == "GBPUSD":
                raise RuntimeError("stored candle file missing")
            return object(), SimpleNamespace()

        def simulate(current_job, result_id, started_at, request, strategy, *args, **kwargs):
            symbol = request.pairs[0]
            saved_ids.append(result_id)
            api.BACKTESTS[result_id] = {
                "id": result_id,
                "name": symbol,
                "strategyName": "Asia Fade",
                "config": {"pairs": [symbol]},
                "dataQuality": {"firstTime": None, "lastTime": None},
                "overview": {"totalTrades": 0, "maxDrawdownPercent": 0},
                "trades": [],
                "assumptions": [],
            }
            return []

        pooled = {
            "id": "pooled-test",
            "kind": "pooled",
        }
        try:
            with (
                patch.object(api, "_last_stored_candle_time", return_value="2026-12-01T00:00:00+00:00"),
                patch.object(api, "_load_backtest_candles", side_effect=load_candles),
                patch.object(api, "_simulator_config", return_value=(object(), None)),
                patch.object(api, "build_strategy", return_value=SimpleNamespace(name="Asia Fade", variant=None)),
                patch.object(api, "_simulate_and_store", side_effect=simulate),
                patch.object(api, "_pooled_result", return_value=pooled) as build_pooled,
            ):
                api._run_all_backtests_job(job, "pooled-test", self.started_at, self.request, {})

            self.assertEqual(job["status"], "completed")
            self.assertEqual(len(saved_ids), len(api.BACKTEST_INSTRUMENTS) - 1)
            failures = build_pooled.call_args.args[-1]
            self.assertEqual(
                failures,
                [{
                    "instrument": "GBPUSD",
                    "reason": "RuntimeError: stored candle file missing",
                    "lastStoredCandleTime": "2026-12-01T00:00:00+00:00",
                }],
            )
        finally:
            for result_id in saved_ids + ["pooled-test"]:
                api.BACKTESTS.pop(result_id, None)

    def test_pooled_summary_uses_r_not_cross_instrument_dollars(self):
        first = {
            "id": "eur-run",
            "name": "EURUSD",
            "strategyName": "Strategy",
            "config": {"pairs": ["EURUSD"]},
            "dataQuality": {"firstTime": None, "lastTime": None},
            "batchData": {"lastStoredCandleTime": None},
            "overview": {"maxDrawdownPercent": 2.0},
            "trades": [{
                "id": "eur-trade",
                "pair": "EURUSD",
                "openedAt": "2026-01-01T00:00:00+00:00",
                "closedAt": "2026-01-01T01:00:00+00:00",
                "rMultiple": 1.0,
                "pnl": 1000000.0,
            }],
        }
        second = {
            **first,
            "id": "jpy-run",
            "config": {"pairs": ["USDJPY"]},
            "trades": [{
                "id": "jpy-trade",
                "pair": "USDJPY",
                "openedAt": "2026-01-02T00:00:00+00:00",
                "closedAt": "2026-01-02T01:00:00+00:00",
                "rMultiple": -1.0,
                "pnl": -0.01,
            }],
        }

        pooled = api._pooled_result(
            "pooled-test",
            self.started_at,
            self.request,
            [first, second],
            [],
            [],
        )

        self.assertEqual(pooled["overview"]["expectancyR"], 0.0)
        self.assertEqual(pooled["overview"]["profitFactorR"], 1.0)
        self.assertAlmostEqual(pooled["overview"]["finalEquityIndex"], 99.96)
        self.assertEqual(pooled["batchData"]["instrumentRows"][0]["expectancyR"], 1.0)

    def test_pooled_trade_and_analysis_ids_are_unique_across_instruments(self):
        pooled_inputs = []
        results = []
        for symbol, exit_reason, r_multiple in (
            ("EURUSD", "take_profit", 1.0),
            ("USDJPY", "stop_loss", -1.0),
        ):
            opened_at = f"2026-01-0{len(results) + 1}T00:00:00+00:00"
            pooled_inputs.append({
                "tradeId": "trd-0",
                "pair": symbol,
                "entryTime": opened_at,
                "rMultiple": r_multiple,
                "volatility": "Normal",
                "structure": "Ranging",
                "session": "London",
                "weekday": "Monday",
                "hour": "00:00",
                "week": "Week 1",
                "month": "2026-01",
                "grade": "A",
                "hasSignal": True,
                "maeR": 0.25,
                "mfeR": 1.0,
                "acs": 0.001,
                "hindsight": {
                    "tradeId": "trd-0",
                    "exitReason": exit_reason,
                    "candlesObserved": 2,
                },
            })
            results.append({
                "id": f"{symbol}-run",
                "name": symbol,
                "strategyName": "Strategy",
                "config": {"pairs": [symbol], "strategyId": "asia_fade"},
                "dataQuality": {"firstTime": opened_at, "lastTime": opened_at},
                "batchData": {"lastStoredCandleTime": None},
                "overview": {"maxDrawdownPercent": 0.0},
                "assumptions": [],
                "trades": [{
                    "id": "trd-0",
                    "pair": symbol,
                    "openedAt": opened_at,
                    "closedAt": opened_at,
                    "exitReason": exit_reason,
                    "rMultiple": r_multiple,
                    "pnl": r_multiple * 10,
                }],
            })

        pooled = api._pooled_result(
            "pooled-test",
            self.started_at,
            self.request,
            results,
            pooled_inputs,
            [],
        )

        expected_ids = {"EURUSD:trd-0", "USDJPY:trd-0"}
        self.assertEqual({trade["id"] for trade in pooled["trades"]}, expected_ids)
        self.assertEqual(
            {point["tradeId"] for point in pooled["maeMfe"]},
            expected_ids,
        )
        self.assertEqual(
            {point["tradeId"] for point in pooled["afterExitAnalysis"]},
            expected_ids,
        )
        exported = api.build_full_backtest_export(pooled, self.started_at)
        exported_by_id = {trade["id"]: trade for trade in exported["trades"]}
        self.assertEqual(
            exported_by_id["EURUSD:trd-0"]["afterExitMeasurements"]["exitReason"],
            "take_profit",
        )
        self.assertEqual(
            exported_by_id["USDJPY:trd-0"]["afterExitMeasurements"]["exitReason"],
            "stop_loss",
        )

    def test_pooled_export_rejects_duplicate_trade_ids(self):
        result = {
            "kind": "pooled",
            "trades": [
                {"id": "EURUSD:trd-0", "pair": "EURUSD", "exitReason": "stop_loss"},
                {"id": "EURUSD:trd-0", "pair": "EURUSD", "exitReason": "take_profit"},
            ],
            "afterExitAnalysis": [],
        }

        with self.assertRaisesRegex(ValueError, "duplicate trade ID"):
            api.build_full_backtest_export(result, self.started_at)

    def test_pooled_export_rejects_mismatched_after_exit_instrument(self):
        result = {
            "kind": "pooled",
            "trades": [{
                "id": "EURUSD:trd-0",
                "pair": "EURUSD",
                "exitReason": "stop_loss",
            }],
            "afterExitAnalysis": [{
                "tradeId": "EURUSD:trd-0",
                "instrument": "EURUSD",
                "pair": "GBPUSD",
                "exitReason": "stop_loss",
            }],
        }

        with self.assertRaisesRegex(ValueError, "after-exit instrument"):
            api.build_full_backtest_export(result, self.started_at)

    def test_pooled_export_rejects_mismatched_after_exit_reason(self):
        result = {
            "kind": "pooled",
            "trades": [{
                "id": "EURUSD:trd-0",
                "pair": "EURUSD",
                "exitReason": "stop_loss",
            }],
            "afterExitAnalysis": [{
                "tradeId": "EURUSD:trd-0",
                "pair": "EURUSD",
                "exitReason": "take_profit",
            }],
        }

        with self.assertRaisesRegex(ValueError, "after-exit reason"):
            api.build_full_backtest_export(result, self.started_at)

    def test_single_export_keeps_the_original_trade_id(self):
        result = {
            "trades": [{"id": "trd-0"}],
            "afterExitAnalysis": [],
        }

        exported = api.build_full_backtest_export(result, self.started_at)

        self.assertEqual(exported["trades"][0]["id"], "trd-0")

    def test_pooled_choose_check_split_uses_global_entry_time(self):
        rows = []
        for timestamp in reversed(range(10)):
            r_value = 1.0 if timestamp < 7 else -1.0
            rows.append(
                {
                    "tradeId": f"trade-{timestamp}",
                    "pair": "EURUSD" if timestamp % 2 == 0 else "GBPUSD",
                    "entryTime": f"2026-01-{timestamp + 1:02d}T00:00:00+00:00",
                    "rMultiple": r_value,
                    "volatility": "Normal",
                    "structure": "Ranging",
                    "session": "London",
                    "weekday": "Monday",
                    "hour": "00:00",
                    "week": "Week 1",
                    "month": "2026-01",
                    "grade": "A",
                    "hasSignal": True,
                    "maeR": 0.5,
                    "mfeR": 1.0,
                    "acs": 0.001,
                    "hindsight": None,
                    "slTpR": [r_value] * (len(SL_MULTIPLES) * len(TP_MULTIPLES)),
                    "acsFactorR": [r_value] * (len(ACS_STOP_FACTORS) * len(ACS_TARGET_FACTORS)),
                }
            )

        result = analyse_pooled_inputs(rows, 2.0)

        self.assertEqual(result["acsFactorRecommendation"]["totalTrades"], 10)
        self.assertEqual(result["acsFactorRecommendation"]["chooseTrades"], 7)
        self.assertEqual(result["acsFactorRecommendation"]["checkTrades"], 3)
        self.assertEqual(
            result["acsFactorRecommendation"]["recommendationSentence"],
            "No factor survived the check period.",
        )

    def test_full_export_heatmap_cells_include_all_three_metric_views(self):
        result = api.build_full_backtest_export(
            {
                "id": "export-test",
                "name": "test",
                "slTpOptimizer": {
                    "cells": [{
                        "slAtrMultiple": 1.0,
                        "tpAtrMultiple": 2.0,
                        "expectancyR": 0.25,
                        "netReturnPercent": 0.5,
                        "profitFactor": 1.4,
                        "winRate": 55.0,
                        "trades": 20,
                    }]
                },
                "trades": [],
                "afterExitAnalysis": [],
            },
            self.started_at,
        )

        cell = result["slTpOptimizer"]["cells"][0]
        self.assertIn("expectancyR", cell)
        self.assertIn("netReturnPercent", cell)
        self.assertIn("profitFactor", cell)
        self.assertFalse(result["exportMetadata"]["candlesIncluded"])
        self.assertEqual(
            result["exportMetadata"]["notice"],
            "Prototype results - unverified; do not treat as proven performance.",
        )


if __name__ == "__main__":
    unittest.main()
