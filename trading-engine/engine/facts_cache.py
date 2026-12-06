"""Saved market facts: calculated once per candle, reused by every backtest.

Before deciding anything, every strategy builds the same "market facts" for the
candle it is looking at (session, Asia range, previous-day levels, daily flip,
EMA 200, volume profile). Those facts depend only on the candles, never on the
strategy or on any setting you tweak, and building them is about 97% of the run
time. So they are built once, saved on this computer, and loaded by every later
run, which then only does the cheap strategy decision.

Where they live: trading-engine/data/store/facts_cache/<SYMBOL>_<TIMEFRAME>_<LOOKBACK>/
The folder is kept out of git (it writes its own .gitignore).

How it stays correct:
- A saved fact is reused only when the candle's time, the start of the window it was
  built from, and a hash of every price in that window all match the candles being
  tested. A revised candle therefore rebuilds every fact whose window contained it.
- If any market-fact code changes (knowledge/, indicators/, strategies/context.py,
  broker/instrument_specs.py, data/timeframes.py) the whole folder is wiped and
  rebuilt automatically.
- To force a full rebuild by hand, delete the facts_cache folder.
"""

import hashlib
import json
import os
import pickle
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

ENGINE_ROOT = Path(__file__).resolve().parent.parent
CACHE_ROOT = ENGINE_ROOT / "data" / "store" / "facts_cache"

MAX_CHUNK_CANDLES = 2000
MIN_CHUNK_CANDLES = 200
STALE_TEMP_SECONDS = 3600
# Bump when the meaning of a saved fact or its index changes. Old folders are then wiped.
CACHE_VERSION = 2
_PRICE_SCALE = 10 ** 8
_HASH_BASE = 0x100000001B3
_HASH_MASK = (1 << 64) - 1
_COLUMN_KEYS = (
    0x9E3779B97F4A7C15,
    0xC2B2AE3D27D4EB4F,
    0x165667B19E3779F9,
    0x27D4EB2F165667C5,
)

_CODE_FOLDERS = ("knowledge", "indicators")
_CODE_FILES = (
    "strategies/context.py",
    "broker/instrument_specs.py",
    "data/timeframes.py",
)


@dataclass
class FactsPlan:
    """What is already saved for a set of candles, and what is still missing."""

    folder: Path
    parts: List[Optional[str]]  # saved part holding each candle's facts, or None
    ranges: List[Tuple[int, int]]  # candle ranges (start, end) still to build
    order: Dict[str, int]  # part name -> age rank (higher = newer)
    missing: int

    def parts_for(self, start: int, end: int) -> List[str]:
        names = {name for name in self.parts[start:end] if name is not None}
        return sorted(names, key=lambda name: self.order[name])


def code_fingerprint() -> str:
    """A hash of every file the market facts are built from."""
    paths: List[Path] = []
    for folder in _CODE_FOLDERS:
        paths.extend((ENGINE_ROOT / folder).rglob("*.py"))
    for name in _CODE_FILES:
        paths.append(ENGINE_ROOT / name)
    digest = hashlib.sha256()
    for path in sorted(set(paths), key=lambda item: item.as_posix()):
        if path.exists():
            digest.update(path.relative_to(ENGINE_ROOT).as_posix().encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def cache_folder(symbol: str, timeframe: str, lookback: int, cache_root=None) -> Path:
    base = Path(cache_root) if cache_root else CACHE_ROOT
    return base / f"{symbol.upper()}_{timeframe.upper()}_{int(lookback)}"


def _open_folder(folder: Path) -> None:
    """Create the folder, wiping it first if the market-fact code or cache format changed."""
    fingerprint = code_fingerprint()
    meta = folder / "meta.json"
    if folder.exists():
        try:
            saved = json.loads(meta.read_text())
        except Exception:
            saved = {}
        if saved.get("code") != fingerprint or saved.get("version") != CACHE_VERSION:
            for item in folder.iterdir():
                if item.is_file():
                    item.unlink()
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder.parent / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n")
    meta.write_text(json.dumps({"code": fingerprint, "version": CACHE_VERSION}))
    now = time.time()
    for leftover in folder.glob("*.tmp"):
        try:
            if now - leftover.stat().st_mtime > STALE_TEMP_SECONDS:
                leftover.unlink()
        except OSError:
            pass


def _window_price_hashes(prices: np.ndarray, lookback: int) -> np.ndarray:
    """A 64-bit rolling hash of every price in each candle's own lookback window.

    A revised candle therefore changes the hash of every fact whose window contains it,
    not only the fact for the revised candle itself.
    """
    scaled = np.rint(prices * _PRICE_SCALE).astype(np.int64).view(np.uint64)
    with np.errstate(over="ignore"):
        values = np.zeros(len(scaled), dtype=np.uint64)
        for column, key in enumerate(_COLUMN_KEYS):
            values ^= scaled[:, column] * np.uint64(key)
        values ^= values >> 33
        values *= np.uint64(0xFF51AFD7ED558CCD)
        values ^= values >> 33
        values *= np.uint64(0xC4CEB9FE1A85EC53)
        values ^= values >> 33
    hashes = np.empty(len(values), dtype=np.uint64)
    if not len(values):
        return hashes
    base = _HASH_BASE
    base_power = pow(base, lookback, 1 << 64)
    running = 0
    items = values.tolist()
    for index, value in enumerate(items):
        running = (running * base + value) & _HASH_MASK
        if index >= lookback:
            running = (running - items[index - lookback] * base_power) & _HASH_MASK
        hashes[index] = running
    return hashes


def candle_table(candles: pd.DataFrame, lookback: int):
    """For each candle: its time, the time its window starts, and a hash of the window's prices."""
    lookback = int(lookback)
    if lookback <= 0:
        raise ValueError("lookback must be a positive whole number of candles")
    times = pd.to_datetime(candles["time"], utc=True)
    t = np.asarray(
        times.dt.tz_convert("UTC").dt.tz_localize(None), dtype="datetime64[ns]"
    ).astype("int64")
    count = len(t)
    first = np.maximum(np.arange(count) + 1 - lookback, 0)
    w = t[first] if count else t
    prices = candles[["open", "high", "low", "close"]].to_numpy(dtype="float64")
    h = _window_price_hashes(prices, lookback)
    return t, w, h


def _load_cache(folder: Path):
    """Read every saved part's index. Newer parts win when a candle is in two parts."""
    index_files = sorted(
        folder.glob("part_*.idx"), key=lambda path: (path.stat().st_mtime_ns, path.name)
    )
    names = [path.name[: -len(".idx")] for path in index_files]
    ts, ws, cs, ranks = [], [], [], []
    for rank, path in enumerate(index_files):
        if not (folder / f"{names[rank]}.pkl").exists():
            continue
        try:
            with open(path, "rb") as handle:
                t, w, c = pickle.load(handle)
        except Exception:
            continue
        ts.append(np.asarray(t, dtype="int64"))
        ws.append(np.asarray(w, dtype="int64"))
        cs.append(np.asarray(c, dtype="float64"))
        ranks.append(np.full(len(t), rank, dtype="int64"))
    if not ts:
        empty = np.zeros(0, dtype="int64")
        return names, empty, empty, np.zeros(0, dtype="float64"), empty
    t_all = np.concatenate(ts)
    w_all = np.concatenate(ws)
    c_all = np.concatenate(cs)
    rank_all = np.concatenate(ranks)
    order = np.lexsort((rank_all, t_all))
    t_sorted = t_all[order]
    last = np.ones(len(t_sorted), dtype=bool)
    last[:-1] = t_sorted[1:] != t_sorted[:-1]
    keep = order[last]
    return names, t_all[keep], w_all[keep], c_all[keep], rank_all[keep]


def _split_ranges(missing: np.ndarray, workers: int) -> List[Tuple[int, int]]:
    if len(missing) == 0:
        return []
    share = -(-len(missing) // (max(1, workers) * 4))
    size = int(min(MAX_CHUNK_CANDLES, max(MIN_CHUNK_CANDLES, share)))
    breaks = np.flatnonzero(np.diff(missing) > 1)
    starts = np.concatenate(([missing[0]], missing[breaks + 1]))
    ends = np.concatenate((missing[breaks], [missing[-1]])) + 1
    ranges: List[Tuple[int, int]] = []
    for start, end in zip(starts.tolist(), ends.tolist()):
        for first in range(start, end, size):
            ranges.append((first, min(first + size, end)))
    return ranges


def make_plan(
    candles: pd.DataFrame,
    symbol: str,
    timeframe: str,
    lookback: int,
    workers: int = 1,
    cache_root=None,
) -> FactsPlan:
    """Check what is saved for these candles and list what still has to be built."""
    folder = cache_folder(symbol, timeframe, lookback, cache_root)
    _open_folder(folder)
    t, w, c = candle_table(candles, lookback)
    if len(np.unique(t)) != len(t):
        raise ValueError("Candle times must be unique to use saved market facts.")
    names, cached_t, cached_w, cached_c, cached_rank = _load_cache(folder)
    count = len(t)
    valid = np.zeros(count, dtype=bool)
    rank_of = np.full(count, -1, dtype="int64")
    if len(cached_t) and count:
        position = np.minimum(np.searchsorted(cached_t, t), len(cached_t) - 1)
        valid = (
            (cached_t[position] == t)
            & (cached_w[position] == w)
            & (cached_c[position] == c)
        )
        rank_of = np.where(valid, cached_rank[position], -1)
    parts = [names[rank] if rank >= 0 else None for rank in rank_of.tolist()]
    order = {name: rank for rank, name in enumerate(names)}
    missing = np.flatnonzero(~valid)
    return FactsPlan(
        folder=folder,
        parts=parts,
        ranges=_split_ranges(missing, workers),
        order=order,
        missing=int(len(missing)),
    )


def build_jobs(plan: FactsPlan, candles_path: str, symbol: str, timeframe: str, lookback: int):
    """One worker job per missing candle range: (module, arguments)."""
    token = uuid.uuid4().hex[:8]
    jobs = []
    for start, end in plan.ranges:
        stem = f"part_{start:09d}_{end - start:06d}_{token}"
        jobs.append(
            (
                "engine.facts_worker",
                [
                    candles_path,
                    str(plan.folder),
                    stem,
                    symbol.upper(),
                    timeframe.upper(),
                    str(int(lookback)),
                    str(start),
                    str(end),
                ],
            )
        )
    return jobs


def save_part(folder, stem: str, facts_by_time: dict, t, w, c) -> None:
    """Write one part. The index is written last, so a part is never half-visible."""
    folder = Path(folder)
    facts_path = folder / f"{stem}.pkl"
    index_path = folder / f"{stem}.idx"
    with open(f"{facts_path}.tmp", "wb") as handle:
        pickle.dump(facts_by_time, handle, protocol=pickle.HIGHEST_PROTOCOL)
    with open(f"{index_path}.tmp", "wb") as handle:
        pickle.dump((np.asarray(t), np.asarray(w), np.asarray(c)), handle)
    os.replace(f"{facts_path}.tmp", facts_path)
    os.replace(f"{index_path}.tmp", index_path)


def load_parts(folder, names: List[str]) -> dict:
    """Load the named parts, oldest first, so newer facts win."""
    facts: dict = {}
    for name in names:
        with open(Path(folder) / f"{name}.pkl", "rb") as handle:
            facts.update(pickle.load(handle))
    return facts
