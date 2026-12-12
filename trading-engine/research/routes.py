"""HTTP endpoints for the Part 2 research features.

Mounted by api.py. Heavy runs reuse api.py's own helpers through a lazy import,
so the matrix runner uses the same simulator, costs and saved-result format as
a single backtest. One strategy/pair failure is recorded and the run continues.
"""

import json
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from research.analysis import (
    extract_period_rows,
    pair_verdict,
    settings_heatmap,
    summarise_result,
)
from research.pair_table import (
    DEFAULT_PAIR_TABLE,
    load_pair_table,
    pairs_for_strategy,
    save_pair_table,
    RETIRED_STRATEGIES,
)
from research.readiness import data_readiness, refresh_readiness
from research import scheduler
from research.alerts import alerts_configured, send_alert, watch_runs
from research.ai_research import router as ai_research_router

router = APIRouter(prefix="/api/research", tags=["research"])
router.include_router(ai_research_router)

MATRIX_DIR = Path(__file__).resolve().parent.parent / "data" / "strategy_matrix_runs"
MATRIX_JOBS: Dict[str, dict] = {}

# Strategies the audit says cannot signal without inputs the normal screen does
# not supply. They are skipped with a reason instead of producing empty results.
UNCONFIGURABLE = {
    "cracker": "Retired and needs a call direction plus two levels the screen does not supply.",
    "all_time_high": "Needs an all-time-high price that the normal run does not supply.",
}


class PairTableRequest(BaseModel):
    table: Dict[str, List[str]]


class MatrixRequest(BaseModel):
    mode: str = "designed"  # "designed" or "all"
    strategyId: Optional[str] = None
    timeframe: str = "H1"
    historyLength: str = "1y"
    startingBalance: float = Field(default=10000.0, gt=0)
    riskPerTradePercent: float = Field(default=1.0, gt=0, le=100)
    dailyLossLimitPercent: float = Field(default=2.0, ge=0, le=100)
    backtestMode: str = "follows_rules"
    useStoredData: bool = True
    dataPart: str = "tuning"  # "tuning" keeps the final 20% untouched; "all" uses everything
    strategyVersion: str = "dossier"  # "dossier" = mentor-dossier settings, "legacy" = old logic


# Settings that switch a strategy to its mentor-dossier version. They are set on
# the strategy directly, not through clean_parameters, because the value
# strategies do not list volume_profile_window as a user-facing setting.
DOSSIER_PARAMETERS = {
    "grabber": {"entry_model": "dossier"},
    "power_ranger": {"dossier_rules": True},
    "intra_range": {"dossier_rules": True},
    "value_area": {"volume_profile_window": "day"},
    "vwap": {"volume_profile_window": "day"},
    "orb_value_reversal": {"volume_profile_window": "day"},
}


@router.get("/pairs")
def get_pairs():
    return {
        "table": load_pair_table(),
        "defaults": DEFAULT_PAIR_TABLE,
        "instruments": ["EURUSD", "GBPUSD", "USDJPY", "XAUUSD", "BTCUSD", "DAX", "US30", "NAS100"],
        "retired": sorted(RETIRED_STRATEGIES),
    }


@router.put("/pairs")
def put_pairs(request: PairTableRequest):
    return {"table": save_pair_table(request.table)}


@router.get("/readiness")
def get_readiness(historyLength: str = "1y"):
    return data_readiness(history_length=historyLength)


@router.post("/readiness/refresh")
def post_readiness_refresh(historyLength: str = "1y"):
    # Metadata only. This endpoint never downloads from cTrader.
    return refresh_readiness(history_length=historyLength)


def _nightly_refresh() -> dict:
    """Download missing recent candles through the backend's existing path."""
    import api as backend

    job = {"status": "running", "currentStep": "Nightly refresh", "progressPercent": 0}
    refreshed = []
    for symbol in backend.BACKTEST_INSTRUMENTS:
        try:
            backend._refresh_candles(symbol, job, progress_prefix="Nightly")
            refreshed.append(symbol)
        except Exception as error:
            refreshed.append(f"{symbol}: {type(error).__name__}")
    return {"refreshed": refreshed}


@router.get("/nightly")
def get_nightly():
    return scheduler.status()


@router.post("/nightly/start")
def post_nightly_start():
    return scheduler.start_nightly_refresh(_nightly_refresh)


@router.get("/alerts/status")
def get_alerts_status():
    return alerts_configured()


@router.post("/alerts/test")
def post_alert_test():
    result = send_alert("Trading bot test alert: alerts are connected.")
    if not result["configured"]["whatsapp"] and not result["configured"]["email"]:
        return {
            **result,
            "message": "No alert method configured. Set WHATSAPP_PHONE and WHATSAPP_API_KEY (or SMTP_* settings).",
        }
    return result


def _result_rows() -> List[dict]:
    import api as backend

    rows = []
    for result_id, result in list(backend.BACKTESTS.items()):
        try:
            rows.append(summarise_result(result))
        except Exception:
            continue
    rows.sort(key=lambda row: row.get("createdAt") or "", reverse=True)
    return rows


@router.get("/results")
def get_result_rows():
    """One sortable table: trades, win rate, profit factor, expectancy R, drawdown."""
    return {"rows": _result_rows(), "tooFewThreshold": 100}


@router.get("/results/{result_id}/periods")
def get_result_periods(result_id: str, period: str = "half_year"):
    import api as backend

    result = backend.BACKTESTS.get(result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown backtest result.")
    rows = extract_period_rows(result.get("trades") or [], period=period)
    return {"resultId": result_id, "period": period, "rows": rows}


@router.get("/results/{result_id}/verdict")
def get_result_verdict(result_id: str):
    import api as backend

    result = backend.BACKTESTS.get(result_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Unknown backtest result.")
    summary = summarise_result(result)
    periods = extract_period_rows(result.get("trades") or [], period="half_year")
    strategy_id = str(result.get("config", {}).get("strategyId", ""))
    return {
        "resultId": result_id,
        "summary": summary,
        "verdict": pair_verdict(summary, periods, strategy_id=strategy_id),
    }


@router.get("/heatmap")
def get_heatmap():
    return settings_heatmap(_result_rows())


def _matrix_thread(job: dict, request: MatrixRequest) -> None:
    import api as backend

    table = load_pair_table()
    if request.strategyId:
        strategies = [request.strategyId]
    elif request.strategyVersion == "2gs_v1_1":
        strategies = list(backend.TWO_GS_STRATEGIES)
    else:
        strategies = [strategy for strategy in backend.STRATEGY_MODULES if strategy not in backend.TWO_GS_STRATEGIES]
    plan = []
    for strategy in strategies:
        if strategy in UNCONFIGURABLE:
            job["skips"].append({"strategy": strategy, "pair": None, "reason": UNCONFIGURABLE[strategy]})
            continue
        pairs = (
            list(backend.BACKTEST_INSTRUMENTS)
            if request.mode == "all"
            else pairs_for_strategy(strategy, table, list(backend.BACKTEST_INSTRUMENTS))
        )
        if strategy in backend.TWO_GS_STRATEGIES:
            pairs = list(backend.TWO_GS_STRATEGIES[strategy])
        if not pairs:
            job["skips"].append(
                {"strategy": strategy, "pair": None, "reason": "No designed instrument in the config file."}
            )
            continue
        for pair in pairs:
            plan.append((strategy, pair))

    job["totalPairs"] = len(plan)
    job["currentStep"] = f"Running {len(plan)} strategy/pair tests"
    results = []
    broker_deadlines = {}
    for index, (strategy, pair) in enumerate(plan):
        if job.get("_cancel"):
            job["status"] = "cancelled"
            break
        job["completedPairs"] = index
        job["progressPercent"] = int(index / max(1, len(plan)) * 100)
        job["currentStep"] = f"{strategy} on {pair} ({index + 1} of {len(plan)})"
        version_params = (
            dict(DOSSIER_PARAMETERS.get(strategy, {})) if request.strategyVersion == "dossier" else {}
        )
        try:
            req = backend.RunAllBacktestsRequest(
                strategyId=strategy,
                name=None,
                variant=None,
                parameters={},
                acsLookbackDays=0,
                afterExitCandles=24,
                dataPart=request.dataPart,
                finalCheckPercent=30.0 if strategy in backend.TWO_GS_STRATEGIES else 20.0,
                pairs=[pair],
                timeframe=request.timeframe,
                historyLength=request.historyLength,
                startingBalance=request.startingBalance,
                currency="USD",
                leverage=100,
                riskPerTradePercent=request.riskPerTradePercent,
                costs=backend.BacktestCostRequest(swapPerNight=0.0),
                applyLiveRiskRules=(request.backtestMode == "follows_rules"),
                backtestMode=request.backtestMode,
                dailyLossLimitPercent=request.dailyLossLimitPercent,
                exitMode="strategy",
                useStoredData=request.useStoredData,
            )
            child_job = {
                "status": "running",
                "progressPercent": 0,
                "currentStep": f"{strategy} on {pair}",
            }
            try:
                strategy_obj = backend.build_strategy(
                    strategy, request.timeframe, None, pair
                )
            except ValueError as error:
                raise RuntimeError(f"strategy cannot start: {error}") from error
            if version_params:
                strategy_obj.parameters = dict(version_params)
            df, data_quality = backend._load_backtest_candles(
                req, pair, child_job, refresh_history=not request.useStoredData
            )
            broker_deadline = broker_deadlines.setdefault(
                pair, time.monotonic() + backend.BACKTEST_BROKER_WAIT_SECONDS
            )
            while time.monotonic() < broker_deadline and not backend._backtest_broker_ready(pair, request.useStoredData):
                if job.get("_cancel"):
                    break
                job["currentStep"] = f"Waiting for cTrader account and {pair} specifications"
                time.sleep(0.25)
            if job.get("_cancel"):
                break
            job["currentStep"] = f"{strategy} on {pair} ({index + 1} of {len(plan)})"
            config, max_exposure_note = backend._simulator_config(req, pair)
            child_id = f"bt-matrix-{uuid.uuid4()}"
            job["_activeChild"] = child_job
            backend._simulate_and_store(
                child_job,
                child_id,
                datetime.now(timezone.utc),
                req,
                strategy_obj,
                df,
                data_quality,
                f"{strategy} · {pair}" + (" · dossier" if version_params else ""),
                dict(version_params),
                config,
                max_exposure_note,
                mark_job_complete=False,
            )
            saved = backend.BACKTESTS.get(child_id)
            if saved is None:
                raise RuntimeError("simulation did not save a result")
            summary = summarise_result(saved)
            periods = extract_period_rows(saved.get("trades") or [], "half_year")
            child_strategy = str(saved.get("config", {}).get("strategyId", "")) or str(saved.get("strategyId", ""))
            results.append(
                {
                    "resultId": child_id,
                    "strategyVersion": request.strategyVersion,
                    "settingsUsed": dict(version_params),
                    "dataPart": request.dataPart,
                    **summary,
                    "strategy": strategy,
                    "pair": pair,
                    "verdict": pair_verdict(summary, periods, strategy_id=child_strategy),
                }
            )
        except Exception as error:
            job["skips"].append(
                {
                    "strategy": strategy,
                    "pair": pair,
                    "reason": f"{type(error).__name__}: {error}"[:300],
                }
            )
        finally:
            job.pop("_activeChild", None)
        job["results"] = results

    job["completedPairs"] = len(results)
    job["progressPercent"] = 100
    if job.get("_cancel"):
        job["status"] = "cancelled"
    else:
        job["status"] = "completed"
        job["currentStep"] = (
            f"Finished {len(results)} tests; {len(job['skips'])} skipped. Results are unverified."
        )
    MATRIX_DIR.mkdir(parents=True, exist_ok=True)
    (MATRIX_DIR / f"{job['jobId']}.json").write_text(
        json.dumps(
            {
                "jobId": job["jobId"],
                "status": job["status"],
                "startedAt": job["startedAt"],
                "finishedAt": datetime.now(timezone.utc).isoformat(),
                "results": job["results"],
                "skips": job["skips"],
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


@router.post("/matrix")
def start_matrix(request: MatrixRequest):
    import api as backend

    if request.mode not in ("designed", "all"):
        raise HTTPException(status_code=400, detail="mode must be 'designed' or 'all'.")
    if request.strategyId and request.strategyId not in backend.STRATEGY_MODULES:
        raise HTTPException(status_code=400, detail=f"Unknown strategy: {request.strategyId}.")
    if request.strategyVersion == "2gs_v1_1" and request.strategyId and request.strategyId not in backend.TWO_GS_STRATEGIES:
        raise HTTPException(status_code=400, detail="Select a v1.1 strategy for this run.")
    if request.strategyVersion == "2gs_v1_1" or request.strategyId in backend.TWO_GS_STRATEGIES:
        selected = [request.strategyId] if request.strategyId else list(backend.TWO_GS_STRATEGIES)
        allowed = set.intersection(*(set(backend.TWO_GS_TIMEFRAMES[name]) for name in selected))
        if request.timeframe not in allowed:
            raise HTTPException(status_code=400, detail=f"Choose a common 2GS timeframe: {', '.join(sorted(allowed))}.")
    if request.backtestMode not in ("all_possible", "follows_rules"):
        raise HTTPException(status_code=400, detail="Unknown backtest mode.")
    job_id = str(uuid.uuid4())
    job = {
        "jobId": job_id,
        "status": "running",
        "progressPercent": 0,
        "currentStep": "Building the strategy/pair plan",
        "startedAt": datetime.now(timezone.utc).isoformat(),
        "totalPairs": 0,
        "completedPairs": 0,
        "results": [],
        "skips": [],
    }
    MATRIX_JOBS[job_id] = job
    watch_runs()
    threading.Thread(
        target=_matrix_thread, args=(job, request), daemon=True
    ).start()
    return job


@router.get("/matrix/{job_id}")
def get_matrix(job_id: str):
    job = MATRIX_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown matrix run.")
    snapshot = {key: value for key, value in job.copy().items() if not key.startswith("_")}
    child = job.get("_activeChild")
    if child is not None and snapshot["status"] == "running":
        snapshot["currentStep"] = f"{snapshot['currentStep']} ? {child['currentStep']}"
        completed = snapshot["completedPairs"]
        fraction = min(1.0, max(0.0, child["progressPercent"] / 100))
        snapshot["progressPercent"] = min(
            99, int(100 * (completed + fraction) / max(1, snapshot["totalPairs"]))
        )
    return snapshot


@router.post("/matrix/{job_id}/cancel")
def cancel_matrix(job_id: str):
    job = MATRIX_JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="Unknown matrix run.")
    job["_cancel"] = True
    return {"jobId": job_id, "status": "cancelling"}
