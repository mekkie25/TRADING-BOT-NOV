"""Strategy matrix and research helpers (Part 2 of the 2026-12-07 request).

These modules are read-only with respect to strategy logic. They describe which
strategy belongs on which instrument, judge finished backtests, slice results by
period, build the settings heatmap, report data readiness and send run alerts.
"""

from research.pair_table import DEFAULT_PAIR_TABLE, load_pair_table, save_pair_table
from research.analysis import (
    extract_period_rows,
    pair_verdict,
    settings_heatmap,
    summarise_result,
)
from research.readiness import data_readiness, refresh_readiness
from research.alerts import notify_run_result, watch_runs

__all__ = [
    "DEFAULT_PAIR_TABLE",
    "load_pair_table",
    "save_pair_table",
    "extract_period_rows",
    "pair_verdict",
    "settings_heatmap",
    "summarise_result",
    "data_readiness",
    "refresh_readiness",
    "notify_run_result",
    "watch_runs",
]
