"""Minimal in-repo diagnostic for STEP 2.

Exercises the EXACT backtest code path the Backtester page uses:

    api.start_backtest(BacktestRequest(...))  ->  MATRIX_JOBS entry
                                                ->  _simulator_config(symbol)
                                                ->  _load_backtest_candles(...)
                                                ->  strategy.on_bar(...) in the loop

It does NOT invent a shortcut: it constructs a real BacktestRequest (with
storedData=True, dataPart and applyLiveRiskRules toggled as requested), starts
the job through the real route, waits for the job to finish, and reads the
stored run report off disk (the same JSON the UI reads).

For each variant it reports:
- cTrader connection state (account facts, EURUSD + pair symbol specs)
- number of signals found
- number of trades
- skipped signals and their reasons
- date range actually used

Variants run:
- dataPart=tuning, applyLiveRiskRules=True
- dataPart=tuning, applyLiveRiskRules=False
- dataPart=all,   applyLiveRiskRules=True

Pair/strategy are fixed to XAUUSD / orb for this diagnostic.
"""

from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

# We import api the same way the backend does; this module lives inside
# trading-engine so the import path already matches.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import api  # noqa: E402
from strategies.registry import build_strategy  # noqa: E402
from strategies.parameters import clean_parameters  # noqa: E402


# ---------------------------------------------------------------------------
# Config for the diagnostic
# ---------------------------------------------------------------------------
PAIR = "XAUUSD"
STRATEGY_ID = "orb"
TIMEFRAME = "M5"
HISTORY_YEARS = 1
MAX_WAIT_SECONDS = 180

DATA_PART_VARIANTS = ["tuning", "tuning", "all"]
APPLY_LIVE_RISK_RULES_VARIANTS = [True, False, True]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _describe(obj: Any, depth: int = 0) -> str:
    if obj is None:
        return "None"
    if isinstance(obj, dict):
        if depth > 3:
            return "{...}"
        return "{" + ", ".join(
            f"{k}: {_describe(v, depth + 1)}" for k, v in obj.items()
        ) + "}"
    if isinstance(obj, (list, tuple)):
        if depth > 3:
            return "[...]"
        return "[" + ", ".join(_describe(v, depth + 1) for v in obj) + "]"
    if isinstance(obj, float):
        if obj != obj:
            return "NaN"
        return repr(obj)
    return repr(obj)


def _read_job(job_id: str) -> Optional[Dict[str, Any]]:
    """Read the stored run JSON the UI would read for a finished job."""
    root = os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "data",
        "strategy_matrix_runs",
    )
    candidate = os.path.join(root, f"{job_id}.json")
    if not os.path.exists(candidate):
        return None
    with open(candidate, "r", encoding="utf-8") as f:
        return json.load(f)


def _run_one(data_part: str, apply_live_risk_rules: bool) -> Dict[str, Any]:
    """Start a single stored-data backtest and return a structured report."""
    # Build the parameters the Backtester page would pass. We keep it minimal:
    # no extra parameters, so the strategy gets its defaults.
    strategy = build_strategy(STRATEGY_ID, TIMEFRAME)
    params = clean_parameters(STRATEGY_ID, {}) if clean_parameters else {}

    req = api.BacktestRequest(
        strategyId=STRATEGY_ID,
        pairs=[PAIR],
        timeframe=TIMEFRAME,
        historyYears=HISTORY_YEARS,
        dataPart=data_part,
        storedData=True,
        costs=api.Costs(spreadPips=1.0, commissionPerLot=0.0, slippagePips=0.0),
        applyLiveRiskRules=apply_live_risk_rules,
        backtestMode="follows_rules",
        startingBalance=10000.0,
        currency="USD",
        leverage=100,
        riskPerTradePercent=1.0,
        brokerAccountType="Standard",
    )

    # The Backtester page calls start_backtest and then polls. We do the same.
    job = api.start_backtest(req)
    job_id = job.get("jobId")
    if not job_id:
        return {
            "dataPart": data_part,
            "applyLiveRiskRules": apply_live_risk_rules,
            "status": "no_job_id",
            "job": job,
            "signalsFound": None,
            "tradesTotal": None,
            "skippedSignals": None,
            "dateRange": None,
            "result": None,
        }

    waited = 0
    last_status = "running"
    while waited < MAX_WAIT_SECONDS and last_status == "running":
        time.sleep(1)
        waited += 1
        status_resp = api.backtest_job_status(job_id)
        last_status = status_resp.get("status", "unknown")

    result = None
    if last_status in ("completed", "failed"):
        result = api.backtest_result(job_id)

    stored = _read_job(job_id)
    return {
        "dataPart": data_part,
        "applyLiveRiskRules": apply_live_risk_rules,
        "status": last_status,
        "job": job,
        "result": result,
        "stored": stored,
        "signalsFound": (result or {}).get("signalsFound"),
        "tradesTotal": (result or {}).get("tradesTotal"),
        "skippedSignals": (result or {}).get("skippedSignals"),
        "dateRange": (result or {}).get("dateRange"),
    }


def main() -> None:
    print("=" * 90)
    print("STEP 2 diagnostic: orb on XAUUSD, stored M5 data, 1y")
    print(f"started {_now_iso()}")
    print("=" * 90)

    # --- cTrader connection state ---
    print("\n--- cTrader connection state ---")
    print("CTRADER_ENV:", os.environ.get("CTRADER_ENV", "NOT SET"))
    print("manager._environment:", getattr(api.live_feed_manager, "_environment", "NOT SET"))
    print("manager.connectionState:", getattr(api.live_feed_manager, "connectionState", "NOT SET"))
    print("manager.get_account_facts():", api.live_feed_manager.get_account_facts())
    for sym in ("EURUSD", PAIR):
        info = api._feed_for(sym).get_symbol_info(sym) if hasattr(api._feed_for(sym), "get_symbol_info") else None
        if info is None:
            info = api.live_feed_manager.get_symbol_info(sym)
        print(f"{sym:8s} symbol_info:", None if info is None else {
            "symbol": info.get("symbol"),
            "pipPosition": info.get("pipPosition"),
            "quoteAssetId": info.get("quoteAssetId"),
            "baseAssetId": info.get("baseAssetId"),
            "lotSizeCents": info.get("lotSizeCents"),
            "minimumVolumeCents": info.get("minimumVolumeCents"),
            "volumeStepCents": info.get("volumeStepCents"),
            "maximumVolumeCents": info.get("maximumVolumeCents"),
            "priceValuePerLot": info.get("priceValuePerLot"),
            "maxExposureCents": info.get("maxExposureCents"),
        })

    # --- backtest variants ---
    print("\n--- backtest variants (stored data, M5, 1y) ---")
    rows: List[Dict[str, Any]] = []
    for data_part, apply_live_risk_rules in zip(DATA_PART_VARIANTS, APPLY_LIVE_RISK_RULES_VARIANTS):
        rows.append(_run_one(data_part, apply_live_risk_rules))

    for r in rows:
        print("\n" + "-" * 90)
        print(f"dataPart={r['dataPart']}, applyLiveRiskRules={r['applyLiveRiskRules']}, status={r['status']}")
        if r["status"] == "failed":
            print("result/failure:", _describe((r.get("result") or r.get("job") or {})))
        elif r["status"] == "running":
            print("still running after", MAX_WAIT_SECONDS, "seconds")
        else:
            print("signalsFound :", r.get("signalsFound"))
            print("tradesTotal  :", r.get("tradesTotal"))
            print("skippedSignals:", _describe(r.get("skippedSignals")))
            print("dateRange    :", _describe(r.get("dateRange")))

    print("\n--- done ---")


if __name__ == "__main__":
    main()
