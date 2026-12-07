"""Data-readiness bars (Part 2 item 2).

Fast by design: only the parquet time column is read, never the prices. The
refresh button re-reads that metadata and the saved-facts folder. It never
contacts cTrader and never downloads candles.
"""

from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

import pandas as pd

from data import bar_store
from engine import facts_cache

HISTORY_YEARS = {
    "1y": 1.0,
    "2y": 2.0,
    "5y": 5.0,
    "10y": 10.0,
    "Max available": None,
}

_LAST_REFRESH: Optional[str] = None


def _status_colour(percent: float) -> str:
    if percent >= 95.0:
        return "green"
    if percent >= 70.0:
        return "amber"
    return "red"


def _facts_state(symbol: str, timeframe: str = "M5") -> str:
    """Whether saved market facts exist for the stored data, or must be rebuilt."""
    folder = facts_cache.cache_folder(symbol, timeframe.upper(), 2000)
    if not folder.exists():
        return "will rebuild (no saved facts)"
    parts = list(folder.glob("*.pkl"))
    if not parts:
        return "will rebuild (no saved parts)"
    meta = folder / "meta.json"
    if not meta.exists():
        return "will rebuild (missing fingerprint)"
    try:
        import json

        saved = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "will rebuild (unreadable fingerprint)"
    if saved.get("version") != facts_cache.CACHE_VERSION:
        return "will rebuild (cache version changed)"
    if saved.get("code") != facts_cache.code_fingerprint():
        return "will rebuild (code changed)"
    return "ready"


def _instrument_row(symbol: str, years: Optional[float]) -> dict:
    path = bar_store.store_path(symbol)
    if not path.exists():
        return {
            "instrument": symbol,
            "storedPercent": 0.0,
            "colour": "red",
            "firstCandle": None,
            "lastCandle": None,
            "requestedYears": years,
            "factsState": "will rebuild (no candles)",
            "lastChecked": _LAST_REFRESH,
            "note": "No stored candles for this instrument.",
        }
    try:
        times = pd.to_datetime(
            pd.read_parquet(path, columns=["time"])["time"], utc=True, errors="coerce"
        ).dropna()
    except (OSError, ValueError, KeyError):
        times = pd.Series([], dtype="datetime64[ns, UTC]")
    if times.empty:
        return {
            "instrument": symbol,
            "storedPercent": 0.0,
            "colour": "red",
            "firstCandle": None,
            "lastCandle": None,
            "requestedYears": years,
            "factsState": "will rebuild (no valid times)",
            "lastChecked": _LAST_REFRESH,
            "note": "Stored file has no usable candle times.",
        }
    first = times.min()
    last = times.max()
    if years is None:
        percent = 100.0
        note = "Max available selected; whatever is stored is used."
    else:
        requested = pd.Timedelta(days=365.25 * years)
        covered = last - first
        percent = min(100.0, covered / requested * 100.0) if requested.total_seconds() else 0.0
        note = (
            f"{covered.days} days stored against {int(years * 365.25)} requested."
        )
    staleness_days = (pd.Timestamp.now(tz="UTC") - last).total_seconds() / 86400
    if staleness_days > 3:
        note += f" Newest candle is {staleness_days:.1f} days old."
    return {
        "instrument": symbol,
        "storedPercent": round(percent, 1),
        "colour": _status_colour(percent),
        "firstCandle": first.isoformat(),
        "lastCandle": last.isoformat(),
        "requestedYears": years,
        "factsState": _facts_state(symbol),
        "lastChecked": _LAST_REFRESH,
        "note": note,
    }


def data_readiness(
    instruments: Optional[List[str]] = None,
    history_length: str = "1y",
) -> dict:
    globals()["_LAST_REFRESH"] = _LAST_REFRESH or datetime.now(timezone.utc).isoformat()
    years = HISTORY_YEARS.get(history_length, 1.0)
    symbols = instruments or [
        "EURUSD", "GBPUSD", "USDJPY", "XAUUSD",
        "BTCUSD", "DAX", "US30", "NAS100",
    ]
    rows = [_instrument_row(symbol.upper(), years) for symbol in symbols]
    return {
        "historyLength": history_length,
        "lastChecked": _LAST_REFRESH,
        "downloadFromBroker": False,
        "rows": rows,
    }


def refresh_readiness(
    instruments: Optional[List[str]] = None,
    history_length: str = "1y",
) -> dict:
    """Re-read local metadata only (no cTrader call, no download)."""
    globals()["_LAST_REFRESH"] = datetime.now(timezone.utc).isoformat()
    return data_readiness(instruments, history_length)
