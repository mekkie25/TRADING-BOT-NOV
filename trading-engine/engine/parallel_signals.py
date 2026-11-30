"""Find a strategy's signals on many CPU cores, then replay them in the simulator.

A strategy's signals depend only on the candles, never on the account balance or on open
trades (the simulator asks about every candle and simply skips signals that arrive while a
trade is open). So the signal search can be split into slices and run in parallel, and the
simulator then replays the saved signals with identical results.
"""

import os
import pickle
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

import pandas as pd

from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Signal

ENGINE_ROOT = Path(__file__).resolve().parent.parent


class BacktestCancelled(Exception):
    """Raised when the person presses Cancel."""


class PrecomputedSignals:
    """A strategy that replays signals that were found earlier. Never needs the candles."""

    def __init__(self, name: str, timeframe: str, symbols: List[str]) -> None:
        self.name = name
        self.timeframe = timeframe
        self.symbols = symbols
        self.needs_candles = False
        self.signals: Dict[object, Signal] = {}

    def on_bar(self, ctx) -> Optional[Signal]:
        return self.signals.get(ctx.current_time)


def default_worker_count() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


def find_signals(
    candles: pd.DataFrame,
    strategy_id: str,
    timeframe: str,
    variant: Optional[str],
    symbol: str,
    workers: Optional[int] = None,
    on_progress: Optional[Callable[[int, int], None]] = None,
    should_cancel: Optional[Callable[[], bool]] = None,
    chunks_per_worker: int = 6,
) -> Dict[object, Signal]:
    """Return {candle close time: Signal} for every candle where the strategy signals."""
    workers = workers or default_worker_count()
    total = len(candles)
    chunk_count = max(1, min(total, workers * chunks_per_worker))
    edges = [round(i * total / chunk_count) for i in range(chunk_count + 1)]
    slices = [(edges[i], edges[i + 1]) for i in range(chunk_count) if edges[i + 1] > edges[i]]
    length = TIMEFRAME_LENGTHS[timeframe.upper()]
    close_times = [stamp.to_pydatetime() + length for stamp in candles["time"]]

    with tempfile.TemporaryDirectory(prefix="signal_search_") as folder:
        candles_path = str(Path(folder) / "candles.parquet")
        candles.to_parquet(candles_path)

        waiting = list(enumerate(slices))
        running = []  # (slice number, process, output path, error file handle)
        finished: Dict[int, str] = {}
        try:
            while waiting or running:
                if should_cancel is not None and should_cancel():
                    raise BacktestCancelled()
                while waiting and len(running) < workers:
                    number, (start, end) = waiting.pop(0)
                    output_path = str(Path(folder) / f"slice_{number}.pkl")
                    error_path = Path(folder) / f"slice_{number}.err"
                    error_handle = open(error_path, "wb")
                    process = subprocess.Popen(
                        [
                            sys.executable, "-m", "engine.signal_worker",
                            candles_path, output_path, strategy_id, timeframe.upper(),
                            variant or "-", symbol, str(start), str(end),
                        ],
                        cwd=str(ENGINE_ROOT),
                        stdout=subprocess.DEVNULL,
                        stderr=error_handle,
                    )
                    running.append((number, process, output_path, error_handle, error_path))
                time.sleep(0.1)
                for item in list(running):
                    number, process, output_path, error_handle, error_path = item
                    code = process.poll()
                    if code is None:
                        continue
                    error_handle.close()
                    running.remove(item)
                    if code != 0:
                        lines = error_path.read_text(errors="replace").strip().splitlines()
                        raise RuntimeError(lines[-1] if lines else f"signal worker exited with {code}")
                    finished[number] = output_path
                    if on_progress is not None:
                        on_progress(len(finished), len(slices))
        finally:
            for _, process, _, error_handle, _ in running:
                process.kill()
                error_handle.close()

        signals: Dict[object, Signal] = {}
        for number in sorted(finished):
            with open(finished[number], "rb") as handle:
                for index, signal in pickle.load(handle).items():
                    signals[close_times[index]] = signal
        return signals
