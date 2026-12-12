"""Run and explain offline exit and weekday comparisons for saved backtests."""

import json
import threading
from dataclasses import replace
from datetime import datetime, timezone
from math import isfinite
from pathlib import Path
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import numpy as np
from fastapi import APIRouter, HTTPException
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field

from analysis.two_gs_exit_study import (
    BRACKETS,
    MIN_TRADES,
    candles_for_run,
    simulation_config,
    summarize_period,
    volatility_at_close,
)
from data.timeframes import TIMEFRAME_LENGTHS
from engine.parallel_signals import BacktestCancelled, PrecomputedSignals, find_signals
from engine.simulator import BacktestSimulator
from strategies.registry import TWO_GS_STRATEGIES, build_strategy


router = APIRouter(prefix="/ai")
STUDIES_DIR = Path(__file__).resolve().parents[1] / "data" / "saved_backtests" / "ai_research"
STUDY_LOCK = threading.Lock()
STUDY: dict = {}
MARKET_ZONE = ZoneInfo("Africa/Johannesburg")
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MIN_WEEKDAY_TRADES = 15
BASES = (
    ("fixed", "Fixed price distances"),
    ("last_20_m5", "Last 20 entry candles"),
    ("trailing_7_days_m5", "Trailing seven days"),
)


class Multipliers(BaseModel):
    stop: float = Field(gt=0, le=20)
    target: float = Field(gt=0, le=40)


class StudyRequest(BaseModel):
    resultId: str = Field(min_length=1, max_length=100)
    kind: Literal["exits", "weekday"] = "exits"
    exitStyle: Literal["managed", "stop_only", "bracket"] = "managed"
    weekday: int = Field(default=3, ge=0, le=6)
    multipliers: Multipliers | None = None


class StudyReplay:
    """Adapt the original signal while retaining its strategy callbacks by default."""

    def __init__(self, original, job, *, sizes=None, bracket=None, style="managed", entry_days=None, skipped_day=None):
        self.original = original
        self.job = job
        self.sizes = sizes
        self.bracket = bracket
        self.style = style
        self.entry_days = entry_days
        self.skipped_day = skipped_day
        if style == "bracket":
            self.close_exit = None
            self.trailing_stop = None

    def __getattr__(self, name):
        return getattr(self.original, name)

    def on_bar(self, context):
        if self.job.get("_cancel"):
            raise BacktestCancelled()
        signal = self.original.on_bar(context)
        if signal is None:
            return None
        if self.entry_days is not None and self.entry_days.get(context.current_time) == self.skipped_day:
            return None
        if self.sizes is None:
            return signal
        size = self.sizes.get(context.current_time, float("nan"))
        if not isfinite(size) or size <= 0:
            return None
        stop, target = self.bracket
        changes = {"sl_mode": "volatility_scaled", "stop_distance": stop * size}
        if self.style != "stop_only":
            changes.update(tp_mode="volatility_scaled", target_distance=target * size)
        if self.style == "bracket":
            changes.update(
                partial_exit_percentages=None, break_even_rule="none", trail_after_first_target=False,
                close_exit_level=None, time_limit_seconds=None, scale_in_fractions=(),
            )
        return replace(signal, **changes)


def _phase(job, percent, text):
    if job.get("_cancel"):
        raise BacktestCancelled()
    job.update(progressPercent=percent, currentStep=text)


def _prepare_strategy(candles, source, symbol, job):
    name, frame, variant = (source[key] for key in ("strategyId", "timeframe", "variant"))
    lookback = source.get("acsLookbackDays", 0)
    changed = source.get("parameters") or {}
    original = build_strategy(name, frame, variant, symbol, acs_lookback_days=lookback)
    original.parameters = dict(changed)
    if hasattr(original, "prepare"):
        original.prepare(candles)
        return original
    replay = PrecomputedSignals(name, frame, [symbol])
    replay.signals = find_signals(
        candles, name, frame, variant, symbol, parameters=changed,
        acs_lookback_days=lookback, should_cancel=lambda: bool(job.get("_cancel")),
    )
    return replay


def _period_results(result, check_start):
    equity = [(point["time"], point["equity"]) for point in result.equity_curve]
    trades = [(t.entry_time, t.exit_time, t.pnl, t.r_multiple) for t in result.trades]
    return {
        "train": summarize_period(equity, trades, False, check_start),
        "check": summarize_period(equity, trades, True, check_start),
    }


def weekday_breakdown(trades, check_start):
    """Group completed trades by Johannesburg entry-fill day and chronological split."""
    grouped = [[[], []] for _ in WEEKDAYS]
    for trade in trades:
        if trade.entry_time < check_start < trade.exit_time:
            continue
        weekday = trade.entry_time.astimezone(MARKET_ZONE).weekday()
        grouped[weekday][int(trade.entry_time >= check_start)].append(trade.r_multiple)

    def stats(values):
        return {
            "trades": len(values), "wins": sum(1 for r in values if r > 0),
            "expectancyR": float(sum(values) / len(values)) if values else None,
        }

    rows = []
    for index, (early, recent) in enumerate(grouped):
        enough = min(len(early), len(recent)) >= MIN_WEEKDAY_TRADES
        rows.append({
            "weekday": index, "label": WEEKDAYS[index], "train": stats(early), "check": stats(recent),
            "negativeBoth": enough and sum(early) < 0 and sum(recent) < 0,
        })
    return rows


def _comparison_finding(row, baseline):
    train, check = row["train"], row["check"]
    delta = check["netReturnPercent"] - baseline["check"]["netReturnPercent"]
    if min(train["trades"], check["trades"]) < MIN_TRADES:
        return {"tone": "caution", "title": "Too few trades for a reliable comparison",
                "detail": f"This experiment recorded {train['trades']} training trades and {check['trades']} check trades. The comparison uses a minimum of {MIN_TRADES} in each period."}
    positive = all(period["netReturnPercent"] > 0 and period["expectancyR"] > 0 for period in (train, check))
    if positive and delta > 0:
        risk_change = check["maxDrawdownPercent"] - baseline["check"]["maxDrawdownPercent"]
        return {"tone": "positive", "title": f"{row['label']} is a candidate for further testing",
                "detail": f"The check return improved by {delta:.2f} percentage points over the original. Maximum drawdown changed by {risk_change:+.2f} points."}
    return {"tone": "caution", "title": "The original has no clear challenger here",
            "detail": f"{row['label']} changed check return by {delta:+.2f} percentage points. A candidate needs positive results in both periods and a higher check return than the original."}


def compare_exits(candles, original, run, source, sizes, split, check_start, baseline, request, job):
    brackets = ((request.multipliers.stop, request.multipliers.target),) if request.multipliers else BRACKETS
    if request.exitStyle == "stop_only":
        brackets = tuple(dict.fromkeys((stop, 0) for stop, _ in brackets))
    training = candles.iloc[:split]
    recent = sizes["last_20_m5"].loc[:check_start]
    fixed_unit = float(recent.median())
    if not isfinite(fixed_unit) or fixed_unit <= 0:
        raise ValueError("The training candles could not establish a positive fixed price distance.")
    distances = {basis: series.to_dict() for basis, series in sizes.items()}
    distances["fixed"] = dict.fromkeys(candles["time"] + TIMEFRAME_LENGTHS[source["timeframe"]], fixed_unit)
    training_rows = []
    checked_rows = []
    for index, (basis, label) in enumerate(BASES):
        candidates = []
        for candidate_index, bracket in enumerate(brackets):
            progress = 25 + int(65 * (index + candidate_index / (len(brackets) + 1)) / len(BASES))
            _phase(job, progress, f"Training · {label} · {candidate_index + 1}/{len(brackets)}")
            trial = run(training, StudyReplay(original, job, sizes=distances[basis], bracket=bracket, style=request.exitStyle))
            train = _period_results(trial, check_start)["train"]
            stop, target = bracket
            candidates.append({"basis": basis, "label": label, "stop": stop, "target": target or None, "train": train})
        training_rows.extend(candidates)
        eligible = [row for row in candidates if row["train"]["trades"] >= MIN_TRADES]
        selected = max(eligible or candidates, key=lambda row: row["train"]["netReturnPercent"])
        _phase(job, 25 + int(65 * (index + 0.9) / len(BASES)), f"Checking · {label}")
        bracket = (selected["stop"], selected["target"] or 0)
        check = run(candles, StudyReplay(original, job, sizes=distances[basis], bracket=bracket, style=request.exitStyle))
        checked_rows.append({**selected, "check": _period_results(check, check_start)["check"]})
    eligible = [row for row in checked_rows if row["train"]["trades"] >= MIN_TRADES]
    preferred = max(eligible or checked_rows, key=lambda row: row["train"]["netReturnPercent"])
    findings = [_comparison_finding(preferred, baseline)]
    comparable = [row for row in eligible if row["check"]["trades"] >= MIN_TRADES]
    if len(comparable) >= 2:
        best_check = max(comparable, key=lambda row: row["check"]["netReturnPercent"])
        check_return = best_check["check"]["netReturnPercent"]
        original_return = baseline["check"]["netReturnPercent"]
        if original_return >= check_return:
            findings.append({
                "tone": "caution", "title": "The original led the check period",
                "detail": f"It returned {original_return:+.2f}%, compared with {check_return:+.2f}% for the highest-return variant with enough trades.",
            })
        elif best_check["basis"] != preferred["basis"]:
            findings.append({
                "tone": "caution", "title": f"{best_check['label']} led the check period",
                "detail": f"It returned {check_return:+.2f}% on {best_check['check']['trades']} trades. Training selected {preferred['label'].lower()}, so treat this check-period leader as a separate hypothesis.",
            })
    return {"variants": checked_rows, "trainingTrials": training_rows, "selectedBasis": preferred["basis"],
            "fixedPriceUnit": fixed_unit, "findings": findings}


def run_study(saved, request, job):
    source = saved["config"]
    symbol = source["pairs"][0]
    _phase(job, 4, "Reading the saved candle window")
    candles = candles_for_run(saved, symbol)
    split = int(len(candles) * 0.7)
    if not 20 <= split < len(candles):
        raise ValueError("The saved history is too short for a chronological split.")
    check_start = candles["time"].iat[split].to_pydatetime()
    _phase(job, 8, "Preparing the original entry signals")
    original = _prepare_strategy(candles, source, symbol, job)
    config = simulation_config(saved, symbol)
    risk_percent = source["riskPerTradePercent"]
    if source["strategyId"] in TWO_GS_STRATEGIES:
        risk_percent = min(risk_percent, 1.0)

    def run(frame, strategy):
        return BacktestSimulator(frame, strategy, source["startingBalance"], risk_percent, symbol=symbol, config=config).run()

    _phase(job, 18, "Verifying the saved baseline")
    replay = run(candles, StudyReplay(original, job))
    overview = saved["overview"]
    if replay.total_trades != overview["totalTrades"] or abs(replay.return_percent - overview["netReturnPercent"]) > 0.02:
        raise ValueError("The original replay differs from this saved result. Run a fresh backtest with the current strategy and candles, then use that result.")
    baseline = _period_results(replay, check_start)
    weekdays = weekday_breakdown(replay.trades, check_start)
    del replay
    if request.kind == "weekday":
        _phase(job, 45, f"Replaying without {WEEKDAYS[request.weekday]} entries")
        opens = candles["time"]
        next_days = opens.shift(-1).dt.tz_convert(MARKET_ZONE).dt.weekday
        entry_days = dict(zip(opens + TIMEFRAME_LENGTHS[source["timeframe"]], next_days))
        variant = run(candles, StudyReplay(original, job, entry_days=entry_days, skipped_day=request.weekday))
        tested = {"basis": "weekday", "label": f"Skip {WEEKDAYS[request.weekday]}", "stop": None, "target": None,
                  **_period_results(variant, check_start)}
        analysis = {"variants": [tested], "selectedBasis": "weekday", "findings": [_comparison_finding(tested, baseline)]}
    else:
        config = replace(config, exit_mode="strategy")
        sizes = volatility_at_close(candles, source["timeframe"])
        analysis = compare_exits(candles, original, run, source, sizes, split, check_start, baseline, request, job)

    weak_days = [day for day in weekdays if day["negativeBoth"]]
    if weak_days:
        day = min(weak_days, key=lambda row: row["check"]["expectancyR"])
        check = day["check"]
        analysis["findings"].append({
            "tone": "caution", "title": f"{day['label']} was negative in both periods",
            "detail": f"The original averaged {check['expectancyR']:+.2f} R on {check['trades']} {day['label']} check trades. {check['wins']} were winners. Use the weekday replay to test the effect of skipping those entries.",
        })
    return {**analysis, "baseline": baseline, "weekdays": weekdays, "checkStart": check_start.isoformat(),
            "firstTime": candles["time"].iat[0].isoformat(), "lastTime": candles["time"].iat[-1].isoformat()}


def _job_snapshot(job):
    return {key: value for key, value in job.copy().items() if not key.startswith("_")}


def _run_job(job, saved, request):
    try:
        result = run_study(saved, request, job)
        _phase(job, 96, "Saving the study")
        terminal = {"status": "completed", "progressPercent": 100, "currentStep": "Study complete", "result": result}
    except BacktestCancelled:
        terminal = {"status": "cancelled", "currentStep": "Study cancelled"}
    except (ValueError, KeyError) as error:
        terminal = {"status": "failed", "currentStep": "Study could not finish", "error": str(error)}
    except Exception as error:
        terminal = {"status": "failed", "currentStep": "Study could not finish", "error": f"{type(error).__name__}: {error}"}

    with STUDY_LOCK:
        snapshot = {**_job_snapshot(job), **terminal, "finishedAt": datetime.now(timezone.utc).isoformat()}
        if job.get("_cancel") and snapshot["status"] == "completed":
            snapshot.update(status="cancelled", currentStep="Study cancelled", result=None)
        try:
            STUDIES_DIR.mkdir(parents=True, exist_ok=True)
            path = STUDIES_DIR / f"{job['jobId']}.json"
            temporary = path.with_suffix(".tmp")
            snapshot = jsonable_encoder(snapshot, custom_encoder={np.generic: lambda value: value.item()})
            temporary.write_text(json.dumps(snapshot, allow_nan=False), encoding="utf-8")
            temporary.replace(path)
        except (OSError, TypeError, ValueError) as error:
            snapshot.update(status="failed", currentStep="Study could not be saved", result=None,
                            error=f"Could not save the study: {error}")
        job.update(snapshot)


@router.get("/studies")
def list_studies():
    with STUDY_LOCK:
        active = _job_snapshot(STUDY) if STUDY else None
    recent = []
    for path in sorted(STUDIES_DIR.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:12]:
        try:
            study = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if active is None or study["jobId"] != active["jobId"]:
            recent.append(study)
    return {"studies": ([active] if active else []) + recent}


@router.post("/studies", status_code=202)
def start_study(request: StudyRequest):
    import api as backend

    saved = backend._get_backtest(request.resultId)
    if saved is None:
        raise HTTPException(status_code=404, detail="Saved backtest not found.")
    source = saved.get("config") or {}
    if (saved.get("kind") == "pooled" or len(source.get("pairs") or []) != 1
            or source.get("strategyId") not in backend.STRATEGY_MODULES or not source.get("executionSpec")
            or not saved.get("dataQuality")):
        raise HTTPException(status_code=400, detail="Choose a saved single-instrument strategy backtest with stored candle data.")
    if request.kind == "exits" and source.get("exitMode") != "strategy":
        raise HTTPException(status_code=400, detail="Exit comparisons require a saved run using Strategy exits.")

    with STUDY_LOCK:
        if STUDY.get("status") in ("running", "cancelling"):
            raise HTTPException(status_code=409, detail="An AI Research study is already running.")
        job = {"jobId": str(uuid4()), "status": "running", "progressPercent": 0, "currentStep": "Starting study",
               "request": request.model_dump(), "name": saved.get("name") or source["strategyId"],
               "timeframe": source["timeframe"], "symbol": source["pairs"][0],
               "label": "Prototype - unverified", "startedAt": datetime.now(timezone.utc).isoformat()}
        STUDY.clear()
        STUDY.update(job)
        threading.Thread(target=_run_job, args=(STUDY, saved, request), daemon=True).start()
        return job


@router.get("/studies/{job_id}")
def get_study(job_id: UUID):
    with STUDY_LOCK:
        if STUDY.get("jobId") == str(job_id):
            return _job_snapshot(STUDY)
    path = STUDIES_DIR / f"{job_id}.json"
    if not path.is_file():
        raise HTTPException(status_code=404, detail="AI Research study not found.")
    return json.loads(path.read_text(encoding="utf-8"))


@router.post("/studies/{job_id}/cancel")
def cancel_study(job_id: UUID):
    with STUDY_LOCK:
        if STUDY.get("jobId") != str(job_id):
            raise HTTPException(status_code=404, detail="Active AI Research study not found.")
        if STUDY["status"] == "running":
            STUDY.update(_cancel=True, status="cancelling", currentStep="Cancelling study")
        return _job_snapshot(STUDY)
