"""Run cTrader-provisioned backtest diagnostics using the real api._simulator_config path.

Reports:
1) cTrader connection state (account facts, symbol specs for EURUSD + the pair)
2) Orb on the pair: signals found, trades, skipped signals + reasons, date range used
3) Repeat with applyLiveRiskRules OFF and dataPart "all".

Chooses the safest option where unclear: it runs exactly the same route the
Backtester page uses (api.start_backtest -> _simulator_config), not a shortcut.
"""
from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd

# Use the venv Python so the project imports cleanly.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import api  # noqa: E402
from data.live_feed_manager import live_feed_manager  # noqa: E402
from strategies.registry import STRATEGY_MODULES, build_strategy  # noqa: E402
from strategies.parameters import clean_parameters  # noqa: E402
from strategies.context import build_market_facts  # noqa: E402

# ---------------------------------------------------------------------------
# Config / tolerances
# ---------------------------------------------------------------------------
PAIR = "XAUUSD"
STRATEGY_ID = "orb"
HISTORY_YEARS = 1
DATA_PARTS = ["tuning", "all"]
RISK_RULE_FLAGS = [True, False]

# BacktestRequest is a pydantic/attrs-style model built in api.py. Reuse its
# constructor signature the same way the Backtester page does.
BacktestRequest = api.BacktestRequest


def describe_datetime(dt: Any) -> str:
    if dt is None:
        return "None"
    try:
        return dt.isoformat()
    except Exception:
        return str(dt)


def run_one(
    data_part: str,
    apply_live_risk_rules: bool,
) -> Dict[str, Any]:
    """Run a single backtest variant and return a structured report."""
    params = clean_parameters(STRATEGY_ID, {}) if clean_parameters else {}
    strategy = build_strategy(STRATEGY_ID, DATA_PARTS[0], params)

    req = BacktestRequest(
        strategyId=STRATEGY_ID,
        pairs=[PAIR],
        timeframe="M5",
        historyYears=HISTORY_YEARS,
        dataPart=data_part,
        storedData=True,
        costs=api.Costs(spreadPips=1, commissionPerLot=0, slippagePips=0),
        entryModel=None,
        dossierRules=False,
        applyLiveRiskRules=apply_live_risk_rules,
        backtestMode="follows_rules",
    )

    # The Backtester page calls start_backtest and polls the job. We do the same
    # here, and wait for the job to finish so we can inspect the stored result.
    job = api.start_backtest(req)
    job_id = job["jobId"]
    status = "running"
    deadline = 120  # seconds
    waited = 0
    while status in ("running",) and waited < deadline:
        import time
        time.sleep(1)
        waited += 1
        job = api.backtest_job_status(job_id)
        status = job.get("status", "unknown")

    result = api.backtest_result(job_id) if status in ("completed", "failed") else None
    return {
        "dataPart": data_part,
        "applyLiveRiskRules": apply_live_risk_rules,
        "status": status,
        "result": result,
        "signal_count": None,
        "trade_count": None,
        "skipped_signals": None,
        "date_range": None,
    }


def main() -> None:
    print("=== cTrader connection diagnostics ===")
    print("CTRADER_ENV :", os.environ.get("CTRADER_ENV", "NOT SET"))
    print("manager env :", getattr(live_feed_manager, "_environment", "NOT SET"))
    print("accountFacts:", live_feed_manager.get_account_facts())
    for sym in ("EURUSD", PAIR):
        info = api._feed_for(sym).get_symbol_info()
        print(f"{sym:8s} symbolInfo:", None if info is None else {
            "symbol": getattr(info, "symbol", None),
            "pipPosition": getattr(info, "pip_position", None),
            "quoteAssetId": getattr(info, "quote_asset_id", None),
            "baseAssetId": getattr(info, "base_asset_id", None),
            "lotSizeCents": getattr(info, "lot_size_cents", None),
            "maxExposureCents": getattr(info, "maximum_exposure_cents", None),
        })

    print()
    print("=== Backtest runs (orb, XAUUSD, 1y, M5) ===")
    rows: List[Dict[str, Any]] = []
    for data_part in DATA_PARTS:
        for apply_live_risk_rules in RISK_RULE_FLAGS:
            report = run_one(data_part, apply_live_risk_rules)
            rows.append(report)

    for r in rows:
        print("-" * 80)
        print(f"dataPart={r['dataPart']}, applyLiveRiskRules={r['applyLiveRiskRules']}, status={r['status']}")
        if r["status"] == "failed":
            print("FAIL:", r.get("result"))
            continue
        res = r.get("result") or {}
        print("signalsFound:", res.get("signalsFound"))
        print("tradesTotal:", res.get("tradesTotal"))
        print("skippedSignals:", res.get("skippedSignals"))
        print("dateRange:", res.get("dateRange"))
        print("metrics:", res.get("metrics"))


if __name__ == "__main__":
    main()
