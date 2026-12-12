"""Find a strategy's signals on many CPU cores, then replay them in the simulator.

A strategy's signals depend only on the candles, never on the account balance or on open
trades (the simulator asks about every candle and simply skips signals that arrive while a
trade is open). So the signal search can be split into slices and run in parallel, and the
simulator then replays the saved signals with identical results.

Saved market facts: before deciding anything, every strategy builds the same market facts
for each candle, and that is almost all of the run time. The facts are built once per
timeframe, saved on this computer (see engine/facts_cache.py) and reused by every later run,
so a run only does the strategy's own decision. The first run on new candles builds
whatever is missing; progress counts both the building and the signal search.

Changed strategy settings: the facts do not depend on any strategy setting, so a run with
changed settings reuses the same saved facts. The settings are written to a small JSON file
that every worker reads (see engine/signal_worker.py).
"""

import json
import os
import pickle
import subprocess
import sys
import tempfile
import time
from collections import deque
from pathlib import Path
from threading import BoundedSemaphore
from typing import Callable, Dict, List, Optional, Tuple

import pandas as pd

from data.timeframes import TIMEFRAME_LENGTHS
from engine import facts_cache
from engine.models import Signal
from strategies.registry import lookback_bars_for

ENGINE_ROOT = Path(__file__).resolve().parent.parent

# Saved facts make each candle cheap, so fewer, larger slices waste less time starting workers.
CACHED_CHUNKS_PER_WORKER = 2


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
    # Share at most half the logical cores, with a memory-friendly ceiling.
    return max(1, min(4, (os.cpu_count() or 2) // 2))


_worker_slots = BoundedSemaphore(default_worker_count())
_worker_creation_flags = getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)


def _read_worker_error(error_path: Path, attempts: int = 40) -> str:
    """Read a worker's error file, retrying while Windows still holds it open.

    A worker can exit while its error file is briefly locked by Windows itself (or a
    virus scanner), and losing that file means losing the only explanation of why the
    worker failed, so the caller would report a meaningless permission error instead.
    """
    for _ in range(attempts):
        try:
            return error_path.read_text(errors="replace").strip()
        except FileNotFoundError:
            return ""
        except PermissionError:
            time.sleep(0.25)
    return ""


def _run_jobs(
    jobs: List[Tuple[str, List[str]]],
    workers: int,
    scratch: str,
    should_cancel: Optional[Callable[[], bool]],
    on_job_done: Callable[[], None],
) -> None:
    """Run jobs within both the per-run and shared backtest worker limits."""
    waiting = deque(enumerate(jobs))
    running = []
    try:
        while waiting or running:
            if should_cancel is not None and should_cancel():
                raise BacktestCancelled()
            while waiting and len(running) < workers and _worker_slots.acquire(blocking=False):
                number, (module, arguments) = waiting.popleft()
                error_path = Path(scratch) / f"{module.rsplit('.', 1)[-1]}_{number}.err"
                try:
                    with error_path.open("wb") as error_file:
                        process = subprocess.Popen(
                            [sys.executable, "-m", module, *arguments],
                            cwd=str(ENGINE_ROOT),
                            stdout=subprocess.DEVNULL,
                            stderr=error_file,
                            creationflags=_worker_creation_flags,
                        )
                except BaseException:
                    _worker_slots.release()
                    raise
                running.append((process, error_path))
            time.sleep(0.1)
            for item in list(running):
                process, error_path = item
                code = process.poll()
                if code is None:
                    continue
                running.remove(item)
                _worker_slots.release()
                if code != 0:
                    lines = _read_worker_error(error_path).splitlines()
                    if lines:
                        raise RuntimeError(lines[-1])
                    raise RuntimeError(f"worker exited with {code} and left no readable error message")
                on_job_done()
    finally:
        for process, _ in running:
            try:
                process.kill()
                process.wait()
            except ProcessLookupError:
                pass
            finally:
                _worker_slots.release()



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
    use_cache: bool = True,
    cache_root=None,
    parameters: Optional[Dict[str, object]] = None,
    acs_lookback_days: int = 0,
) -> Dict[object, Signal]:
    """Return {candle close time: Signal} for every candle where the strategy signals.

    `parameters` holds changed strategy settings; None or empty means the strategy's defaults.
    """
    if isinstance(acs_lookback_days, bool) or not isinstance(acs_lookback_days, int) or acs_lookback_days < 0:
        raise ValueError("acs_lookback_days must be a non-negative integer.")
    workers = workers or default_worker_count()
    total = len(candles)
    length = TIMEFRAME_LENGTHS[timeframe.upper()]
    close_times = [stamp.to_pydatetime() + length for stamp in candles["time"]]
    lookback = (
        lookback_bars_for(strategy_id, timeframe)
        if use_cache and acs_lookback_days == 0
        else None
    )

    with tempfile.TemporaryDirectory(prefix="signal_search_") as folder:
        candles_path = str(Path(folder) / "candles.parquet")
        candles.to_parquet(candles_path)

        parameters_arguments: List[str] = []
        if parameters:
            parameters_path = str(Path(folder) / "parameters.json")
            with open(parameters_path, "w", encoding="utf-8") as handle:
                json.dump(parameters, handle)
            parameters_arguments = [f"--parameters={parameters_path}"]

        plan = None
        build_list: List[Tuple[str, List[str]]] = []
        if lookback is not None:
            plan = facts_cache.make_plan(
                candles, symbol, timeframe, lookback, workers=workers, cache_root=cache_root
            )
            build_list = facts_cache.build_jobs(plan, candles_path, symbol, timeframe, lookback)
            chunks_per_worker = min(chunks_per_worker, CACHED_CHUNKS_PER_WORKER)

        chunk_count = max(1, min(total, workers * chunks_per_worker))
        edges = [round(i * total / chunk_count) for i in range(chunk_count + 1)]
        slices = [(edges[i], edges[i + 1]) for i in range(chunk_count) if edges[i + 1] > edges[i]]

        steps_total = len(build_list) + len(slices)
        steps_done = [0]

        def step_done() -> None:
            steps_done[0] += 1
            if on_progress is not None:
                on_progress(steps_done[0], steps_total)

        if build_list:
            _run_jobs(build_list, workers, folder, should_cancel, step_done)
            plan = facts_cache.make_plan(
                candles, symbol, timeframe, lookback, workers=workers, cache_root=cache_root
            )
            if plan.ranges:
                raise RuntimeError("Saved market facts are still incomplete after building them.")

        jobs: List[Tuple[str, List[str]]] = []
        outputs: List[str] = []
        for number, (start, end) in enumerate(slices):
            output_path = str(Path(folder) / f"slice_{number}.pkl")
            arguments = [
                candles_path, output_path, strategy_id, timeframe.upper(),
                variant or "-", symbol, str(start), str(end),
                f"--acs-lookback-days={acs_lookback_days}",
            ]
            if plan is not None:
                arguments += [str(lookback), str(plan.folder), ",".join(plan.parts_for(start, end))]
            arguments += parameters_arguments
            jobs.append(("engine.signal_worker", arguments))
            outputs.append(output_path)
        _run_jobs(jobs, workers, folder, should_cancel, step_done)

        signals: Dict[object, Signal] = {}
        for output_path in outputs:
            with open(output_path, "rb") as handle:
                for index, signal in pickle.load(handle).items():
                    signals[close_times[index]] = signal
        return signals
