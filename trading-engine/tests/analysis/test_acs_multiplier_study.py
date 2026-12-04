import unittest
from datetime import datetime, timedelta, timezone
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import time
from unittest.mock import patch

import numpy as np
import pandas as pd

from engine.parallel_signals import BacktestCancelled
from engine.models import Direction, Signal
from engine.simulator import BacktestConfig, execution_spec_from_config
from analysis.acs_multiplier_study import (
    _recommend,
    _instrument_config,
    InstrumentExecution,
    _strategy_baseline,
    _strategy_baseline_entries,
    _strategy_summary_lines,
    _top_check_cells,
    _resolve_instrument_execution,
    _conversion_lookup,
    _grid_analysis,
    _replay_signal_set,
    _replay_path,
    average_candle_size_before_signal,
    effective_stop_distance,
    run_baseline_matrix,
    run_baseline,
    run_incremental_study,
    run_study,
    main,
    split_choose_and_check,
)


START = datetime(2026, 1, 1, tzinfo=timezone.utc)
UNIT_CONFIG = BacktestConfig(
    pip_size=1.0,
    pip_value_per_lot=1.0,
    spread_pips=0.0,
    slippage_pips=0.0,
    commission_per_lot_per_side=0.0,
)
CACHE_COSTS = {
    "spreadPips": 1.0,
    "commissionPerLot": 7.0,
    "slippagePips": 0.0,
}
CACHE_EURUSD = {
    "quoteCurrency": "USD",
    "currencyConversion": None,
    "costs": CACHE_COSTS,
    "executionSpec": {
        "symbol": "EURUSD",
        "quoteCurrency": "USD",
        "pipSize": 0.0001,
        "unitsPerLot": 100000,
        "priceValuePerUnit": 100000,
        "pipValuePerLot": 10,
        "minimumLots": 0.01,
        "lotStep": 0.01,
        "maximumLots": 100,
    },
}


def make_candles(rows, timeframe_minutes=15):
    return pd.DataFrame(
        {
            "time": [
                START + timedelta(minutes=timeframe_minutes * index)
                for index in range(len(rows))
            ],
            "open": [row[0] for row in rows],
            "high": [row[1] for row in rows],
            "low": [row[2] for row in rows],
            "close": [row[3] for row in rows],
        }
    )


class AcsMultiplierStudyTests(unittest.TestCase):
    def test_acs_uses_only_completed_candles_strictly_before_signal(self):
        candles = make_candles(
            [
                (10, 12, 9, 11),
                (11, 15, 10, 14),
                (14, 100, 1, 50),
                (50, 200, 0, 100),
            ]
        )

        value = average_candle_size_before_signal(candles, "M15", 2, 2)

        self.assertEqual(value, 4.0)
        changed_signal_and_future = candles.copy()
        changed_signal_and_future.loc[2:, "high"] = [500, 900]
        changed_signal_and_future.loc[2:, "low"] = [-100, -400]
        self.assertEqual(
            average_candle_size_before_signal(changed_signal_and_future, "M15", 2, 2),
            value,
        )

    def test_buy_target_and_stop_results(self):
        target = make_candles([(100, 102, 99.5, 101)])
        stop = make_candles([(100, 101, 98, 99)])

        target_result = _replay_path(
            Direction.BUY, 100, 1, 2, target, 0, UNIT_CONFIG, "M15"
        )
        stop_result = _replay_path(
            Direction.BUY, 100, 1, 2, stop, 0, UNIT_CONFIG, "M15"
        )

        self.assertEqual(target_result.exit_reason, "take_profit")
        self.assertAlmostEqual(target_result.r_multiple, 2.0)
        self.assertEqual(stop_result.exit_reason, "stop_loss")
        self.assertAlmostEqual(stop_result.r_multiple, -1.0)

    def test_sell_target_and_stop_results(self):
        target = make_candles([(100, 100.5, 98, 99)])
        stop = make_candles([(100, 102, 99, 101)])

        target_result = _replay_path(
            Direction.SELL, 100, 1, 2, target, 0, UNIT_CONFIG, "M15"
        )
        stop_result = _replay_path(
            Direction.SELL, 100, 1, 2, stop, 0, UNIT_CONFIG, "M15"
        )

        self.assertEqual(target_result.exit_reason, "take_profit")
        self.assertAlmostEqual(target_result.r_multiple, 2.0)
        self.assertEqual(stop_result.exit_reason, "stop_loss")
        self.assertAlmostEqual(stop_result.r_multiple, -1.0)

    def test_both_touched_counts_the_stop_first(self):
        candles = make_candles([(100, 103, 98, 100)])

        result = _replay_path(
            Direction.BUY, 100, 1, 2, candles, 0, UNIT_CONFIG, "M15"
        )

        self.assertEqual(result.exit_reason, "stop_loss_both_touched")
        self.assertAlmostEqual(result.r_multiple, -1.0)

    def test_gap_through_stop_fills_at_open(self):
        candles = make_candles([(98, 100, 97, 99)])

        result = _replay_path(
            Direction.BUY, 100, 1, 2, candles, 0, UNIT_CONFIG, "M15"
        )

        self.assertEqual(result.exit_reason, "stop_loss_gap")
        self.assertAlmostEqual(result.r_multiple, -2.0)

    def test_open_trade_at_end_of_data_closes_at_last_close(self):
        candles = make_candles([(100, 100.5, 99.5, 100.25)])

        result = _replay_path(
            Direction.BUY, 100, 1, 2, candles, 0, UNIT_CONFIG, "M15"
        )

        self.assertEqual(result.exit_reason, "end_of_data")
        self.assertAlmostEqual(result.r_multiple, 0.25)

    def test_structural_acs_floor_only_moves_a_closer_stop(self):
        moved, changed = effective_stop_distance(
            Direction.BUY, 100, 2, 1.5, "structural_acs_floor", 99
        )
        unchanged, unchanged_flag = effective_stop_distance(
            Direction.BUY, 100, 2, 1.5, "structural_acs_floor", 95
        )

        self.assertEqual(moved, 3.0)
        self.assertTrue(changed)
        self.assertEqual(unchanged, 5.0)
        self.assertFalse(unchanged_flag)

    def test_choose_and_check_split_is_chronological_and_non_overlapping(self):
        rows = [{"entry_ts": stamp, "r_multiple": float(stamp)} for stamp in range(10)]

        choose, check = split_choose_and_check(rows)

        self.assertEqual([row["entry_ts"] for row in choose], list(range(7)))
        self.assertEqual([row["entry_ts"] for row in check], [7, 8, 9])
        self.assertLess(max(row["entry_ts"] for row in choose), min(row["entry_ts"] for row in check))

    def test_candidate_replay_skips_overlapping_signals_but_allows_exit_candle_signal(self):
        candles = make_candles(
            [
                (100, 100.5, 99.5, 100),
                (100, 101, 99.5, 100),
                (100, 103, 100, 102),
                (102, 102.5, 101.5, 102),
            ]
        )
        entries = [
            {
                "signal": Signal(Direction.BUY),
                "signal_index": index,
                "entry_index": index + 1,
                "entry_ts": index,
                "entry_mid": 100.0 if index < 3 else 102.0,
                "volatility_regime": "Normal",
                "session": "London",
                "market_structure": "Ranging",
            }
            for index in (0, 1, 2)
        ]

        outcomes = _replay_signal_set(
            entries,
            candles,
            "M15",
            UNIT_CONFIG,
            {0: 1.0, 1: 1.0, 2: 1.0},
            "acs",
            1.0,
            2.0,
        )

        self.assertEqual([row["signal_index"] for row in outcomes], [0, 2])
        self.assertEqual(outcomes[0]["exitReason"], "take_profit")

    def test_grid_emits_choose_check_metrics_and_walk_forward_fields(self):
        candles = make_candles(
            [
                (100, 100.2, 99.8, 100),
                (100, 100.2, 99.8, 100),
                (100, 100.2, 99.8, 100),
            ]
        )
        entries = [
            {
                "signal": Signal(Direction.BUY),
                "signal_index": 0,
                "entry_index": 1,
                "entry_ts": 1,
                "entry_mid": 100.0,
                "volatility_regime": "Normal",
                "session": "London",
                "market_structure": "Ranging",
            }
        ]
        acs_series = {lookback: np.ones(len(candles)) for lookback in (14, 20, 50)}

        cells, _ = _grid_analysis(
            entries,
            candles,
            "M15",
            UNIT_CONFIG,
            acs_series,
            "test",
        )

        self.assertEqual(len(cells), 3 * 2 * 7 * 8)
        first = cells[0]
        self.assertEqual(first["all"]["trades"], 1)
        self.assertEqual(first["choose"]["trades"], 0)
        self.assertEqual(first["check"]["trades"], 1)
        self.assertEqual(first["chooseStatus"], "LOW SAMPLE")
        self.assertIn("walkForward", first)

    def test_no_check_positive_plateau_means_no_recommendation(self):
        cells = [
            {
                "acsLookbackCandles": 14,
                "stopMode": "acs",
                "stopFactor": stop,
                "targetFactor": target,
                "choose": {"trades": 120, "expectancyR": 0.1},
                "check": {"trades": 40, "expectancyR": -0.01},
            }
            for stop, target in ((0.75, 1.5), (1.0, 1.5), (1.0, 2.0), (1.0, 3.0), (1.5, 2.0))
        ]

        self.assertIsNone(_recommend(cells))
        self.assertTrue(
            all(cell["recommendationStatus"] == "Check-period expectancy is not positive."
                for cell in cells)
        )

    def test_positive_neighbouring_factors_can_form_a_recommendation(self):
        cells = []
        for stop, target in ((0.75, 2.0), (1.0, 1.5), (1.0, 2.0), (1.0, 3.0), (1.5, 2.0)):
            choose_expectancy = 0.10 if (stop, target) == (1.0, 2.0) else 0.08
            cells.append(
                {
                    "acsLookbackCandles": 14,
                    "stopMode": "acs",
                    "stopFactor": stop,
                    "targetFactor": target,
                    "choose": {"trades": 120, "expectancyR": choose_expectancy},
                    "check": {"trades": 40, "expectancyR": 0.05},
                }
            )

        recommendation = _recommend(cells)

        self.assertIsNotNone(recommendation)
        self.assertEqual(recommendation["stopFactor"], 1.0)
        self.assertEqual(recommendation["targetFactor"], 2.0)
        self.assertEqual(recommendation["stableNeighbourCount"], 4)

    def test_cache_execution_spec_uses_backtest_shared_shape_and_costs(self):
        config = _instrument_config(
            "EURUSD",
            CACHE_EURUSD["executionSpec"],
            CACHE_COSTS,
        )

        self.assertEqual(config.pip_size, 0.0001)
        self.assertEqual(config.pip_value_per_lot, 10.0)
        self.assertEqual(config.spread_pips, 1.0)
        self.assertEqual(config.commission_per_lot_per_side, 7.0)
        self.assertEqual(config.slippage_pips, 0.0)
        self.assertEqual(
            execution_spec_from_config("EURUSD", config),
            CACHE_EURUSD["executionSpec"],
        )

    def test_cached_spec_is_used_when_live_backtest_source_is_disconnected(self):
        with patch(
            "analysis.acs_multiplier_study._live_backtest_config",
            return_value=None,
        ):
            execution = _resolve_instrument_execution(
                "EURUSD",
                {"EURUSD": CACHE_EURUSD},
            )

        self.assertEqual(execution.source, "cache")
        self.assertEqual(execution.execution_spec, CACHE_EURUSD["executionSpec"])
        self.assertEqual(execution.costs, CACHE_COSTS)

    def test_live_config_is_preferred_and_costs_still_come_from_cache(self):
        live_config = BacktestConfig(
            pip_size=0.0001,
            pip_value_per_lot=10.0,
            minimum_lots=0.01,
            lot_step=0.01,
            maximum_lots=100.0,
        )
        with patch(
            "analysis.acs_multiplier_study._live_backtest_config",
            return_value=live_config,
        ):
            execution = _resolve_instrument_execution(
                "EURUSD",
                {"EURUSD": CACHE_EURUSD},
            )

        self.assertEqual(execution.source, "cTrader")
        self.assertEqual(execution.costs, CACHE_COSTS)
        self.assertEqual(execution.execution_spec, CACHE_EURUSD["executionSpec"])

    def test_currency_conversion_uses_only_completed_m1_candles(self):
        conversion_candles = pd.DataFrame(
            {
                "time": pd.to_datetime([START, START + timedelta(minutes=1)], utc=True),
                "close": [100.0, 200.0],
            }
        )
        with patch(
            "analysis.acs_multiplier_study.bar_store.load_m1",
            return_value=conversion_candles,
        ):
            usd_jpy_rate = _conversion_lookup(
                "USDJPY",
                conversion_spec={
                    "symbol": "USDJPY",
                    "operation": "divide",
                    "quoteCurrency": "JPY",
                    "accountCurrency": "USD",
                },
            )
            dax_rate = _conversion_lookup("DAX")

        self.assertIsNone(usd_jpy_rate(START + timedelta(seconds=59)))
        self.assertAlmostEqual(usd_jpy_rate(START + timedelta(minutes=1)), 0.01)
        self.assertAlmostEqual(dax_rate(START + timedelta(minutes=1)), 100.0)

    def test_dax_without_cached_spec_is_skipped_and_failed(self):
        report = run_study(
            symbols=["DAX"],
            strategies=[],
            report_directory=None,
        )

        self.assertEqual(report["skippedInstruments"][0]["instrument"], "DAX")
        self.assertEqual(report["skippedInstruments"][0]["specSource"], "unavailable")
        self.assertEqual(report["results"], [])
        self.assertEqual(report["failures"], report["skippedInstruments"])

    def test_baseline_path_does_not_run_the_acs_grid(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            cache_path.write_text(json.dumps({"EURUSD": CACHE_EURUSD}), encoding="utf-8")
            candles = make_candles(
                [
                    (1.0, 1.1, 0.9, 1.0),
                    (1.0, 1.1, 0.9, 1.0),
                    (1.0, 1.1, 0.9, 1.0),
                ]
            )
            with (
                patch(
                    "analysis.acs_multiplier_study._live_backtest_config",
                    return_value=None,
                ),
                patch(
                    "analysis.acs_multiplier_study.bar_store.load_candles",
                    return_value=candles,
                ),
                patch("analysis.acs_multiplier_study.find_signals", return_value={}),
                patch(
                    "analysis.acs_multiplier_study._grid_analysis",
                    side_effect=AssertionError("baseline must not execute the ACS grid"),
                ),
            ):
                report = run_baseline(
                    symbols=["EURUSD"],
                    spec_cache_path=cache_path,
                )

        self.assertEqual(report["results"][0]["baselineStructural"]["trades"], 0)
        self.assertEqual(report["results"][0]["specSource"], "cache")

    def test_run_study_can_record_a_baseline_only_conversion_check(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            cache_path.write_text(json.dumps({"EURUSD": CACHE_EURUSD}), encoding="utf-8")
            candles = make_candles(
                [
                    (1.0, 1.1, 0.9, 1.0),
                    (1.0, 1.1, 0.9, 1.0),
                    (1.0, 1.1, 0.9, 1.0),
                ]
            )
            with (
                patch(
                    "analysis.acs_multiplier_study._live_backtest_config",
                    return_value=None,
                ),
                patch(
                    "analysis.acs_multiplier_study.bar_store.load_candles",
                    return_value=candles,
                ),
                patch("analysis.acs_multiplier_study.find_signals", return_value={}),
            ):
                report = run_study(
                    symbols=[],
                    strategies=[],
                    report_directory=None,
                    spec_cache_path=cache_path,
                    baseline_check_symbols=["EURUSD"],
                )

        self.assertEqual(report["baselineChecks"][0]["instrument"], "EURUSD")
        self.assertEqual(report["baselineChecks"][0]["baselineStructural"]["trades"], 0)
        self.assertEqual(report["costsByInstrument"]["EURUSD"], CACHE_COSTS)

    def test_strategy_baseline_uses_signal_exits_and_counts_one_replayable_trade(self):
        candles = make_candles(
            [
                (100, 100.5, 99.5, 100),
                (100, 103, 99.5, 102),
                (102, 102.5, 101.5, 102),
            ]
        )
        signal = Signal(
            Direction.BUY,
            sl_mode="fixed",
            tp_mode="fixed",
            stop_distance=1.0,
            target_distance=2.0,
        )
        entries = [
            {
                "signal": signal,
                "signal_index": 0,
                "entry_index": 1,
                "entry_ts": 1,
                "entry_mid": 100.0,
            }
        ]

        baseline = _strategy_baseline(entries, candles, UNIT_CONFIG, "test-baseline")

        self.assertEqual(baseline["trades"], 1)
        self.assertEqual(baseline["winRatePct"], 100.0)
        self.assertEqual(baseline["expectancyR"], 2.0)
        self.assertEqual(baseline["skippedSetups"], 0)

    def test_baseline_matrix_prints_one_default_variant_row_per_strategy_pair(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            cache_path.write_text(json.dumps({"EURUSD": {}}), encoding="utf-8")
            candles = make_candles(
                [
                    (1.0, 1.1, 0.9, 1.0),
                    (1.0, 1.1, 0.9, 1.0),
                    (1.0, 1.1, 0.9, 1.0),
                ]
            )
            mocked_execution = InstrumentExecution(
                config=UNIT_CONFIG,
                execution_spec=CACHE_EURUSD["executionSpec"],
                costs=CACHE_COSTS,
                conversion_spec=None,
                quote_currency="USD",
                source="cache",
            )
            signal_cache = {}
            output = StringIO()
            with (
                patch(
                    "analysis.acs_multiplier_study.STRATEGY_MODULES",
                    {"asia_fade": "strategies.asia_fade", "cracker": "strategies.cracker"},
                ),
                patch(
                    "analysis.acs_multiplier_study.default_variant_for",
                    side_effect=lambda strategy: (
                        "sweep_reclaim" if strategy == "asia_fade" else None
                    ),
                ),
                patch(
                    "analysis.acs_multiplier_study._resolve_instrument_execution",
                    return_value=mocked_execution,
                ),
                patch(
                    "analysis.acs_multiplier_study.bar_store.load_candles",
                    return_value=candles,
                ),
                patch("analysis.acs_multiplier_study.find_signals", return_value={}),
                redirect_stdout(output),
            ):
                report = run_baseline_matrix(
                    symbols=["EURUSD"],
                    spec_cache_path=cache_path,
                    print_lines=True,
                    signal_cache=signal_cache,
                )

        self.assertEqual(len(report["results"]), 2)
        self.assertEqual(len(output.getvalue().splitlines()), 2)
        self.assertIn("asia_fade/sweep_reclaim EURUSD", output.getvalue())
        self.assertIn("cracker EURUSD", output.getvalue())
        self.assertTrue(all(row["thin"] for row in report["results"]))
        self.assertTrue(all("THIN (<150 trades)" in line for line in output.getvalue().splitlines()))
        self.assertEqual(
            set(signal_cache),
            {
                ("asia_fade", "sweep_reclaim", "EURUSD"),
                ("cracker", None, "EURUSD"),
            },
        )

    def test_strategy_summary_reports_best_plateau_or_no_recommendation_reason(self):
        summaries = _strategy_summary_lines(
            [
                {
                    "strategy": "asia_fade",
                    "variant": "sweep_reclaim",
                    "recommendation": {
                        "stableNeighbourCount": 3,
                        "check": {"expectancyR": 0.05},
                        "choose": {"expectancyR": 0.1},
                        "acsLookbackCandles": 20,
                        "stopFactor": 1.0,
                        "targetFactor": 2.0,
                    },
                },
                {
                    "strategy": "cracker",
                    "variant": None,
                    "recommendation": None,
                    "cells": [
                        {"recommendationStatus": "Choose-period expectancy is not positive."}
                    ],
                },
            ]
        )

        self.assertIn("best plateau found", summaries[2]["summary"])
        self.assertIn("no recommendation", summaries[3]["summary"])
        self.assertIn("Choose-period expectancy is not positive", summaries[3]["summary"])

    def test_baseline_matrix_blocks_unconfigured_all_time_high_before_signal_search(self):
        with tempfile.TemporaryDirectory() as directory:
            cache_path = Path(directory) / "cache.json"
            cache_path.write_text(json.dumps({"EURUSD": {}}), encoding="utf-8")
            candles = make_candles([(1.0, 1.1, 0.9, 1.0), (1.0, 1.1, 0.9, 1.0)])
            mocked_execution = InstrumentExecution(
                config=UNIT_CONFIG,
                execution_spec=CACHE_EURUSD["executionSpec"],
                costs=CACHE_COSTS,
                conversion_spec=None,
                quote_currency="USD",
                source="cache",
            )
            with (
                patch(
                    "analysis.acs_multiplier_study.STRATEGY_MODULES",
                    {"all_time_high": "strategies.all_time_high"},
                ),
                patch(
                    "analysis.acs_multiplier_study.default_variant_for",
                    return_value="breakout",
                ),
                patch(
                    "analysis.acs_multiplier_study._resolve_instrument_execution",
                    return_value=mocked_execution,
                ),
                patch(
                    "analysis.acs_multiplier_study.bar_store.load_candles",
                    return_value=candles,
                ),
                patch("analysis.acs_multiplier_study.find_signals") as find_signals_mock,
            ):
                report = run_baseline_matrix(
                    symbols=["EURUSD"],
                    spec_cache_path=cache_path,
                    print_lines=False,
                )

        find_signals_mock.assert_not_called()
        self.assertIn("requires ath_price or all_time_high", report["results"][0]["failure"])

    def test_all_time_high_without_required_price_is_blocked_before_signal_search(self):
        candles = make_candles(
            [
                (1.0, 1.1, 0.9, 1.0),
                (1.0, 1.1, 0.9, 1.0),
            ]
        )
        with (
            patch(
                "analysis.acs_multiplier_study.find_signals",
                side_effect=AssertionError("missing input should be detected first"),
            ),
            self.assertRaisesRegex(ValueError, "requires ath_price or all_time_high"),
        ):
            _strategy_baseline_entries(
                "EURUSD",
                "all_time_high",
                "breakout",
                candles,
                workers=1,
            )

    def test_precomputed_baseline_signals_skip_a_second_strategy_search(self):
        candles = make_candles(
            [
                (1.0, 1.1, 0.9, 1.0),
                (1.0, 1.1, 0.9, 1.0),
            ]
        )
        with patch(
            "analysis.acs_multiplier_study.find_signals",
            side_effect=AssertionError("precomputed signals should be reused"),
        ):
            entries = _strategy_baseline_entries(
                "EURUSD",
                "cracker",
                None,
                candles,
                workers=1,
                signals={},
            )

        self.assertEqual(entries, [])

    def test_summary_explains_strategy_without_required_grid_inputs(self):
        summaries = _strategy_summary_lines(
            [],
            [
                {
                    "strategy": "all_time_high",
                    "reason": "all_time_high requires ath_price or all_time_high.",
                }
            ],
        )

        self.assertIn("no recommendation", summaries[0]["summary"])
        self.assertIn("requires ath_price", summaries[0]["summary"])

    def test_incremental_study_writes_pair_and_skips_it_on_rerun(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache_path = root / "cache.json"
            cache_path.write_text(json.dumps({"EURUSD": CACHE_EURUSD}), encoding="utf-8")
            report_directory = root / "reports"
            partial_directory = report_directory / "acs_partial"
            candles = make_candles([(1.0, 1.1, 0.9, 1.0), (1.0, 1.1, 0.9, 1.0)])
            mocked_execution = InstrumentExecution(
                config=UNIT_CONFIG,
                execution_spec=CACHE_EURUSD["executionSpec"],
                costs=CACHE_COSTS,
                conversion_spec=None,
                quote_currency="USD",
                source="cache",
            )
            pair_info = {
                "strategy": "cracker",
                "variant": None,
                "instrument": "EURUSD",
                "specSource": "cache",
                "signalCount": 0,
                "baselineStructural": None,
                "cells": [],
                "recommendation": None,
                "recommendationSentence": "No factor survived the check period.",
                "conditionRecommendations": [],
            }
            with (
                patch(
                    "analysis.acs_multiplier_study.STRATEGY_MODULES",
                    {"cracker": "strategies.cracker"},
                ),
                patch(
                    "analysis.acs_multiplier_study.default_variant_for",
                    return_value=None,
                ),
                patch(
                    "analysis.acs_multiplier_study._resolve_instrument_execution",
                    return_value=mocked_execution,
                ),
                patch(
                    "analysis.acs_multiplier_study._config_with_conversion",
                    return_value=UNIT_CONFIG,
                ),
                patch(
                    "analysis.acs_multiplier_study.bar_store.load_candles",
                    return_value=candles,
                ),
                patch(
                    "analysis.acs_multiplier_study.find_signals",
                    return_value={},
                ) as signal_search,
                patch(
                    "analysis.acs_multiplier_study._study_pair",
                    return_value=(pair_info, {}),
                ),
            ):
                first = run_incremental_study(
                    symbols=["EURUSD"],
                    report_directory=report_directory,
                    partial_directory=partial_directory,
                    spec_cache_path=cache_path,
                )
            signal_search.assert_called_once()
            self.assertTrue(
                (partial_directory / "cracker_default_EURUSD.json").exists()
            )
            self.assertEqual(first["pairCounts"]["completed"], 1)

            with (
                patch(
                    "analysis.acs_multiplier_study.STRATEGY_MODULES",
                    {"cracker": "strategies.cracker"},
                ),
                patch(
                    "analysis.acs_multiplier_study.default_variant_for",
                    return_value=None,
                ),
                patch(
                    "analysis.acs_multiplier_study.find_signals",
                    side_effect=AssertionError("saved pair must be skipped"),
                ) as signal_search,
            ):
                second = run_incremental_study(
                    symbols=["EURUSD"],
                    report_directory=report_directory,
                    partial_directory=partial_directory,
                    spec_cache_path=cache_path,
                )

        signal_search.assert_not_called()
        self.assertEqual(second["pairCounts"]["completed"], 1)
        self.assertEqual(second["pairProgress"][0]["status"], "complete")

    def test_incremental_study_records_signal_discovery_timeout(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache_path = root / "cache.json"
            cache_path.write_text(json.dumps({"EURUSD": CACHE_EURUSD}), encoding="utf-8")
            candles = make_candles([(1.0, 1.1, 0.9, 1.0), (1.0, 1.1, 0.9, 1.0)])
            mocked_execution = InstrumentExecution(
                config=UNIT_CONFIG,
                execution_spec=CACHE_EURUSD["executionSpec"],
                costs=CACHE_COSTS,
                conversion_spec=None,
                quote_currency="USD",
                source="cache",
            )

            def timed_out_search(*args, **kwargs):
                time.sleep(0.07)
                if kwargs["should_cancel"]():
                    raise BacktestCancelled()
                return {}

            with (
                patch(
                    "analysis.acs_multiplier_study.STRATEGY_MODULES",
                    {"cracker": "strategies.cracker"},
                ),
                patch(
                    "analysis.acs_multiplier_study.default_variant_for",
                    return_value=None,
                ),
                patch(
                    "analysis.acs_multiplier_study._resolve_instrument_execution",
                    return_value=mocked_execution,
                ),
                patch(
                    "analysis.acs_multiplier_study._config_with_conversion",
                    return_value=UNIT_CONFIG,
                ),
                patch(
                    "analysis.acs_multiplier_study.bar_store.load_candles",
                    return_value=candles,
                ),
                patch(
                    "analysis.acs_multiplier_study.find_signals",
                    side_effect=timed_out_search,
                ),
            ):
                report = run_incremental_study(
                    symbols=["EURUSD"],
                    report_directory=root / "reports",
                    partial_directory=root / "reports" / "acs_partial",
                    spec_cache_path=cache_path,
                    signal_timeout_minutes=0.001,
                )

        self.assertEqual(report["pairCounts"]["timedOut"], 1)
        self.assertEqual(
            report["timedOutPairs"][0]["reason"],
            "TIMEOUT after 0.001 minutes",
        )

    def test_top_check_cells_require_both_minimum_samples(self):
        valid = {
            "strategy": "cracker",
            "variant": None,
            "instrument": "EURUSD",
            "cells": [
                {
                    "acsLookbackCandles": 20,
                    "stopMode": "acs",
                    "stopFactor": 1.0,
                    "targetFactor": 2.0,
                    "choose": {"trades": 100},
                    "check": {"trades": 30, "expectancyR": 0.5},
                },
                {
                    "acsLookbackCandles": 20,
                    "stopMode": "acs",
                    "stopFactor": 1.5,
                    "targetFactor": 3.0,
                    "choose": {"trades": 99},
                    "check": {"trades": 30, "expectancyR": 4.0},
                },
                {
                    "acsLookbackCandles": 50,
                    "stopMode": "acs",
                    "stopFactor": 2.0,
                    "targetFactor": 4.0,
                    "choose": {"trades": 100},
                    "check": {"trades": 29, "expectancyR": 3.0},
                },
            ],
        }

        top = _top_check_cells([valid])

        self.assertEqual(len(top), 1)
        self.assertEqual(top[0]["checkExpectancyR"], 0.5)

    def test_cli_flag_enables_all_declared_variants(self):
        with patch(
            "analysis.acs_multiplier_study.run_incremental_study",
            return_value={
                "pairCounts": {"completed": 0, "timedOut": 0, "failed": 0}
            },
        ) as study:
            main(["--all-variants"])

        study.assert_called_once_with(include_all_variants=True)


if __name__ == "__main__":
    unittest.main()
