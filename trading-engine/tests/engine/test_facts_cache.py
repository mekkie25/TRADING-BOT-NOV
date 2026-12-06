"""Tests for the saved market facts.

Run from the trading-engine folder:
    python -m unittest tests.engine.test_facts_cache -v

They prove that facts loaded from the saved cache are identical to facts built live,
that nothing is rebuilt when nothing changed, that only the candles whose window changed
are rebuilt, that changed market-fact code wipes the cache, and that a whole backtest
signal search gives the same signals with and without the saved facts.
Everything is saved in a temporary folder, never in your real cache.
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from engine import facts_cache
from engine.parallel_signals import _run_jobs, find_signals
from strategies.context import build_market_facts

SYMBOL = "EURUSD"
TIMEFRAME = "H1"


def synthetic_candles(count: int) -> pd.DataFrame:
    rng = np.random.default_rng(7)
    times = pd.date_range("2026-01-05 00:00", periods=count, freq="h", tz="UTC")
    close = 1.10 + np.cumsum(rng.normal(0, 0.0008, count))
    open_ = np.concatenate(([close[0]], close[:-1]))
    wick = np.abs(rng.normal(0, 0.0005, count)) + 0.0002
    return pd.DataFrame(
        {
            "time": times,
            "open": open_,
            "high": np.maximum(open_, close) + wick,
            "low": np.minimum(open_, close) - wick,
            "close": close,
        }
    )


def roundtrip(candles: pd.DataFrame) -> pd.DataFrame:
    """Candles as the backtester sees them: saved to a file and read back."""
    with tempfile.TemporaryDirectory() as scratch:
        path = str(Path(scratch) / "candles.parquet")
        candles.to_parquet(path)
        return pd.read_parquet(path)


def same_text(value) -> str:
    """repr() with the two spellings of "UTC" made equal; they mean the same thing."""
    return repr(value).replace("zoneinfo.ZoneInfo(key='UTC')", "datetime.timezone.utc")


def build_missing(candles: pd.DataFrame, lookback: int, cache_root: str, workers: int = 2):
    """Build whatever is missing the same way a backtest does, then return the new plan."""
    with tempfile.TemporaryDirectory() as scratch:
        path = str(Path(scratch) / "candles.parquet")
        candles.to_parquet(path)
        plan = facts_cache.make_plan(
            candles, SYMBOL, TIMEFRAME, lookback, workers=workers, cache_root=cache_root
        )
        jobs = facts_cache.build_jobs(plan, path, SYMBOL, TIMEFRAME, lookback)
        _run_jobs(jobs, workers, scratch, None, lambda: None)
    return facts_cache.make_plan(
        candles, SYMBOL, TIMEFRAME, lookback, workers=workers, cache_root=cache_root
    )


class SavedFactsTests(unittest.TestCase):
    def test_saved_facts_are_identical_to_facts_built_live(self):
        lookback = 100
        candles = roundtrip(synthetic_candles(300))
        with tempfile.TemporaryDirectory() as cache_root:
            plan = build_missing(candles, lookback, cache_root)
            self.assertEqual(plan.ranges, [])
            saved = facts_cache.load_parts(plan.folder, plan.parts_for(0, len(candles)))
            t, _, _ = facts_cache.candle_table(candles, lookback)
            spec = get_instrument_spec(SYMBOL)
            length = TIMEFRAME_LENGTHS[TIMEFRAME]
            for index in (0, 40, 99, 100, 150, 299):
                window = candles.iloc[max(0, index + 1 - lookback) : index + 1]
                live = build_market_facts(
                    window, TIMEFRAME, candles["time"].iloc[index].to_pydatetime() + length, spec
                )
                self.assertEqual(same_text(saved[int(t[index])]), same_text(live), f"candle {index}")

    def test_nothing_is_rebuilt_when_nothing_changed(self):
        candles = synthetic_candles(250)
        with tempfile.TemporaryDirectory() as cache_root:
            build_missing(candles, 100, cache_root)
            again = facts_cache.make_plan(candles, SYMBOL, TIMEFRAME, 100, 2, cache_root)
            self.assertEqual(again.ranges, [])
            self.assertEqual(again.missing, 0)

    def test_new_candles_at_the_end_only_build_the_new_candles(self):
        candles = synthetic_candles(300)
        with tempfile.TemporaryDirectory() as cache_root:
            build_missing(candles.iloc[:250].reset_index(drop=True), 100, cache_root)
            plan = facts_cache.make_plan(candles, SYMBOL, TIMEFRAME, 100, 2, cache_root)
            self.assertEqual(plan.missing, 50)

    def test_a_shifted_start_rebuilds_only_candles_whose_window_changed(self):
        lookback = 100
        candles = synthetic_candles(300)
        shifted = candles.iloc[50:].reset_index(drop=True)
        with tempfile.TemporaryDirectory() as cache_root:
            build_missing(candles, lookback, cache_root)
            plan = facts_cache.make_plan(shifted, SYMBOL, TIMEFRAME, lookback, 2, cache_root)
            self.assertEqual(plan.missing, lookback - 1)
            self.assertEqual(sum(end - start for start, end in plan.ranges), lookback - 1)
            rebuilt = build_missing(shifted, lookback, cache_root)
            self.assertEqual(rebuilt.missing, 0)

    def test_a_revised_candle_inside_the_window_rebuilds_every_fact_that_used_it(self):
        lookback = 100
        candles = roundtrip(synthetic_candles(300))
        with tempfile.TemporaryDirectory() as cache_root:
            build_missing(candles, lookback, cache_root)
            revised = candles.copy()
            revised.loc[120, "high"] = revised.loc[120, "high"] + 0.0001
            plan = facts_cache.make_plan(revised, SYMBOL, TIMEFRAME, lookback, 2, cache_root)
            # Candle 150's own prices did not change, but its window contains candle 120.
            self.assertIsNone(plan.parts[150])
            self.assertIsNone(plan.parts[120])
            self.assertIsNone(plan.parts[219])
            self.assertIsNotNone(plan.parts[220])
            self.assertEqual(plan.missing, lookback)
            rebuilt = build_missing(revised, lookback, cache_root)
            self.assertEqual(rebuilt.missing, 0)

    def test_changed_market_fact_code_wipes_the_saved_facts(self):
        candles = synthetic_candles(250)
        with tempfile.TemporaryDirectory() as cache_root:
            build_missing(candles, 100, cache_root)
            with mock.patch.object(facts_cache, "code_fingerprint", lambda: "changed"):
                plan = facts_cache.make_plan(candles, SYMBOL, TIMEFRAME, 100, 2, cache_root)
            self.assertEqual(plan.missing, len(candles))


class WholeSearchTests(unittest.TestCase):
    def test_signal_search_is_identical_with_and_without_saved_facts(self):
        candles = synthetic_candles(480)
        with tempfile.TemporaryDirectory() as cache_root:
            live = find_signals(
                candles, "asia_fade", TIMEFRAME, None, SYMBOL, workers=2, use_cache=False
            )
            first = find_signals(
                candles, "asia_fade", TIMEFRAME, None, SYMBOL, workers=2, cache_root=cache_root
            )
            second = find_signals(
                candles, "asia_fade", TIMEFRAME, None, SYMBOL, workers=2, cache_root=cache_root
            )
        as_text = lambda found: {key: same_text(value) for key, value in found.items()}
        self.assertEqual(as_text(first), as_text(live))
        self.assertEqual(as_text(second), as_text(live))


if __name__ == "__main__":
    unittest.main()
