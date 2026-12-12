"""The parallel signal search must give exactly the same backtest as the normal run."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore, Lock
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from engine import parallel_signals
from engine.parallel_signals import BacktestCancelled, PrecomputedSignals, find_signals
from engine.simulator import BacktestSimulator
from strategies.registry import build_strategy


def random_candles(count, minutes=5, seed=5):
    rng = np.random.default_rng(seed)
    start = datetime(2026, 3, 2, tzinfo=timezone.utc)
    times = [start + timedelta(minutes=minutes * i) for i in range(count)]
    close = 1.10 + np.cumsum(rng.normal(0, 0.0003, count))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 0.0003, count)
    low = np.minimum(open_, close) - rng.uniform(0, 0.0003, count)
    return pd.DataFrame(
        {"time": times, "open": open_, "high": high, "low": low, "close": close,
         "volume": rng.integers(50, 500, count)}
    )


def summary(result):
    return (
        result.total_trades,
        round(result.final_balance, 6),
        [(t.entry_time, t.exit_time, t.direction.value, round(t.pnl, 6)) for t in result.trades],
        len(result.skipped_signals),
    )


class ParallelSignalTests(unittest.TestCase):
    def test_parallel_search_then_replay_matches_the_normal_run_exactly(self):
        candles = random_candles(700)
        normal = BacktestSimulator(
            df=candles,
            strategy=build_strategy("ema_200_pullback", "M5"),
            starting_balance=10000.0,
            risk_percent=1.0,
        ).run()

        replay = PrecomputedSignals("ema_200_pullback", "M5", ["EURUSD"])
        simulator = BacktestSimulator(
            df=candles, strategy=replay, starting_balance=10000.0, risk_percent=1.0
        )
        progress = []
        replay.signals = find_signals(
            simulator.df, "ema_200_pullback", "M5", None, "EURUSD",
            workers=2, on_progress=lambda done, total: progress.append((done, total)),
        )
        replayed = simulator.run()

        self.assertGreater(normal.total_trades + len(normal.skipped_signals), 0)
        self.assertEqual(summary(replayed), summary(normal))
        self.assertEqual(progress[-1][0], progress[-1][1])

    def test_cancel_stops_the_search(self):
        with self.assertRaises(BacktestCancelled):
            find_signals(
                random_candles(300), "ema_200_pullback", "M5", None, "EURUSD",
                workers=2, should_cancel=lambda: True,
            )

    def test_a_worker_error_is_reported_with_its_reason(self):
        with self.assertRaises(RuntimeError) as caught:
            find_signals(random_candles(50), "not_a_strategy", "M5", None, "EURUSD", workers=1)
        self.assertIn("Unknown strategy", str(caught.exception))


    def test_simultaneous_runs_share_the_worker_budget(self):
        active = 0
        peak = 0
        started = 0
        lock = Lock()

        def launch(*_args, **_kwargs):
            nonlocal active, peak, started
            with lock:
                active += 1
                started += 1
                peak = max(peak, active)
            polls = 0

            def poll():
                nonlocal polls, active
                polls += 1
                if polls < 2:
                    return None
                with lock:
                    active -= 1
                return 0

            return SimpleNamespace(poll=poll)

        with TemporaryDirectory() as directory:
            folders = [Path(directory) / name for name in ("first", "second")]
            for folder in folders:
                folder.mkdir()
            with patch.object(parallel_signals, "_worker_slots", BoundedSemaphore(1)), patch.object(
                parallel_signals.subprocess, "Popen", side_effect=launch
            ), ThreadPoolExecutor(max_workers=2) as pool:
                runs = [
                    pool.submit(parallel_signals._run_jobs, [("engine.signal_worker", [])], 2, folder, None, lambda: None)
                    for folder in folders
                ]
                for run in runs:
                    run.result(timeout=10)

        self.assertEqual((started, active, peak), (2, 0, 1))


if __name__ == "__main__":
    unittest.main()
