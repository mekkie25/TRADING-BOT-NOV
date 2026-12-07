"""Nightly automatic data refresh (Part 2 item 5).

A background thread runs once a day at NIGHTLY_REFRESH_HOUR (UTC, default 02).
The actual download is supplied by the API as a callback, so this module does
not reach into the cTrader client itself. The refresh status is written to
data/nightly_refresh.json and is shown next to the readiness bars.

Set NIGHTLY_REFRESH_ENABLED=0 to switch it off.
"""

import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Optional

STATUS_PATH = Path(__file__).resolve().parent.parent / "data" / "nightly_refresh.json"

_STARTED = False
_LAST_RUN: Optional[str] = None


def _enabled() -> bool:
    return os.getenv("NIGHTLY_REFRESH_ENABLED", "1").strip() not in ("0", "false", "off")


def _hour() -> int:
    try:
        return max(0, min(23, int(os.getenv("NIGHTLY_REFRESH_HOUR", "2"))))
    except ValueError:
        return 2


def status() -> dict:
    if STATUS_PATH.exists():
        try:
            return json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return {
        "enabled": _enabled(),
        "hourUtc": _hour(),
        "lastRun": None,
        "lastResult": "not run yet",
    }


def _write(status_payload: dict) -> None:
    STATUS_PATH.parent.mkdir(parents=True, exist_ok=True)
    STATUS_PATH.write_text(json.dumps(status_payload, indent=2) + "\n", encoding="utf-8")


def start_nightly_refresh(refresh: Callable[[], dict]) -> dict:
    """Start the once-a-day thread. Safe to call repeatedly."""
    global _STARTED
    if _STARTED or not _enabled():
        return status()
    _STARTED = True

    def next_run(now: datetime) -> datetime:
        target = now.replace(hour=_hour(), minute=0, second=0, microsecond=0)
        if target <= now:
            target += timedelta(days=1)
        return target

    def loop() -> None:
        while True:
            wait = (next_run(datetime.now(timezone.utc)) - datetime.now(timezone.utc)).total_seconds()
            time.sleep(max(60, wait))
            started = datetime.now(timezone.utc).isoformat()
            try:
                detail = refresh()
                payload = {
                    "enabled": True,
                    "hourUtc": _hour(),
                    "lastRun": started,
                    "lastResult": "ok",
                    "detail": detail,
                }
            except Exception as error:
                payload = {
                    "enabled": True,
                    "hourUtc": _hour(),
                    "lastRun": started,
                    "lastResult": f"failed: {type(error).__name__}: {error}"[:300],
                }
            _write(payload)

    threading.Thread(target=loop, name="nightly-data-refresh", daemon=True).start()
    return status()
