import json
import threading
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import datetime, time as datetime_time, timezone
from math import ceil
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Tuple

from fastapi import FastAPI, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
import numpy as np
import pandas as pd
from broker.costs import default_spread_pips, resolve_costs
from broker.ctrader_symbol_specs import build_ctrader_forex_spec
from broker.lot_sizing import calculate_lot_size
from broker.instrument_specs import get_instrument_spec
from analytics.backtest_analysis import (
    analyse_backtest,
    analyse_exit_review,
    analyse_pooled_inputs,
    empty_analysis,
    summarize_exit_review,
)
from data import bar_store, synthesizer
from data.data_quality import inspect_candle_data
from data.live_feed_hub import LiveFeedHub
from data.live_feed_manager import live_feed_manager
from data.timeframes import TIMEFRAME_LENGTHS
from knowledge.asia_levels import SAST
from knowledge.operational_definitions import close_back_rejection
from engine.simulator import (
    BacktestConfig as SimulatorConfig,
    execution_spec_from_config,
)
from engine.parallel_signals import (
    BacktestCancelled,
    PrecomputedSignals,
    default_worker_count,
    find_signals,
)
from engine.simulator import BacktestSimulator
from strategies.parameters import clean_parameters, describe_changes, settings_for
from strategies.registry import (
    STRATEGY_MODULES,
    TWO_GS_NAMES,
    TWO_GS_STRATEGIES,
    TWO_GS_TIMEFRAMES,
    EvaluateStrategy,
    build_strategy,
    default_variant_for,
    variants_for,
    warm_all,
)
from strategies.context import build_market_facts
from strategies.validation_trivial import ValidationTrivial
from pydantic import BaseModel, Field
import uuid

# The live feed for all watched instruments. EURUSD is the primary feed and the
# only one that reads the account balance.
live_feed_hub = LiveFeedHub(live_feed_manager)

PAIR_DISPLAY_NAMES = {
    "EURUSD": "EUR/USD",
    "GBPUSD": "GBP/USD",
    "USDJPY": "USD/JPY",
    "AUDUSD": "AUD/USD",
    "USDZAR": "USD/ZAR",
    "XAUUSD": "XAU/USD",
    "BTCUSD": "BTC/USD",
    "DAX": "DAX (German 30)",
    "US30": "US30",
    "NAS100": "NAS100",
}

BACKTEST_INSTRUMENTS = (
    "EURUSD",
    "GBPUSD",
    "USDJPY",
    "XAUUSD",
    "BTCUSD",
    "DAX",
    "US30",
    "NAS100",
)
SYMBOL_CHECK_INSTRUMENTS = ("EURUSD", "BTCUSD", "US30", "NAS100", "DAX")
DAX_SYMBOL_ALIASES_CHECKED = ("GER40", "DE40", "DE30", "GER30", "DAX40")
DAX_SPEC_WAIT_SECONDS = 20
BACKTEST_BROKER_WAIT_SECONDS = 60
USD_QUOTED_BACKTEST_SYMBOLS = frozenset(
    {"EURUSD", "GBPUSD", "XAUUSD", "BTCUSD", "US30", "NAS100"}
)
APP_VERSION = "1.0.0"
POOLED_CURVE_APPROXIMATION = (
    "Normalized chronological index starting at 100; each pooled trade applies "
    "R multiplied by configured risk percent. Overlapping instrument trades are "
    "treated sequentially, not as concurrent portfolio positions."
)

USD_CONVERSION_SPECS = {
    "USDJPY": {
        "quoteCurrency": "JPY",
        "symbol": "USDJPY",
        "operation": "divide",
    },
    "DAX": {
        "quoteCurrency": "EUR",
        "symbol": "EURUSD",
        "operation": "multiply",
    },
}

ASIA_FADE_LEVEL_LABELS = [
    "Asia high",
    "Asia low",
    "Previous-day high",
    "Previous-day low",
    "Previous-day equilibrium",
]


def _build_usd_conversion_rate_lookup(
    instrument: str,
    conversion_candles: Optional[pd.DataFrame] = None,
) -> Tuple[
    Optional[Callable[[datetime], Optional[float]]],
    Optional[Dict[str, str]],
]:
    conversion = USD_CONVERSION_SPECS.get(instrument.upper())
    if conversion is None:
        return None, None

    source_symbol = conversion["symbol"]
    candles = (
        bar_store.load_m1(source_symbol)
        if conversion_candles is None
        else conversion_candles.copy()
    )
    if not {"time", "close"}.issubset(candles.columns):
        raise RuntimeError(
            f"Stored {source_symbol} M1 conversion data must include time and close."
        )
    if candles.empty:
        completed_times_ns = np.array([], dtype=np.int64)
        closes = np.array([], dtype=float)
    else:
        times = pd.to_datetime(candles["time"], utc=True, errors="coerce")
        closes = pd.to_numeric(candles["close"], errors="coerce").to_numpy(dtype=float)
        if times.isna().any() or not times.is_monotonic_increasing or times.duplicated().any():
            raise RuntimeError(
                f"Stored {source_symbol} M1 conversion timestamps must be valid, unique, and chronological."
            )
        if not np.isfinite(closes).all() or (closes <= 0).any():
            raise RuntimeError(
                f"Stored {source_symbol} M1 conversion closes must be positive finite prices."
            )
        completed_times_ns = (
            (times + pd.Timedelta(minutes=1))
            .astype("datetime64[ns, UTC]")
            .astype("int64")
            .to_numpy()
        )

    def rate_at(timestamp: datetime) -> Optional[float]:
        event_time = pd.Timestamp(timestamp)
        if event_time.tzinfo is None:
            raise ValueError("Currency conversion lookup times must be timezone-aware.")
        event_time_ns = event_time.tz_convert("UTC").value
        index = int(np.searchsorted(completed_times_ns, event_time_ns, side="right")) - 1
        if index < 0:
            return None
        price = float(closes[index])
        if conversion["operation"] == "divide":
            return 1.0 / price
        return price

    return rate_at, {
        "quoteCurrency": conversion["quoteCurrency"],
        "accountCurrency": "USD",
        "symbol": source_symbol,
        "operation": conversion["operation"],
        "rateTiming": "last completed M1 close at or before the event time",
    }


def _feed_for(symbol: str):
    try:
        return live_feed_hub.get(symbol)
    except KeyError:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown instrument {symbol}. Available: {', '.join(live_feed_hub.symbols)}.",
        ) from None


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.live_feed_manager = live_feed_manager
    app.state.live_feed_hub = live_feed_hub
    # Load every strategy once, before the first request, so the screen never waits
    # several seconds for the strategy list to be built.
    timings = warm_all()
    print(
        "Strategy warm-up: imports {imports}s, settings {settings}s, total {total}s".format(
            **timings
        ),
        flush=True,
    )
    live_feed_hub.start()
    # Mark the API as ready for UI startup checks.
    app.state.strategies_warmed = True
    # Part 2 research: a run alert watcher and the optional nightly refresh.
    try:
        from research.alerts import watch_runs

        watch_runs()
    except Exception as error:  # never block startup for an optional alert
        print(f"Alert watcher not started: {error}", flush=True)
    try:
        from research import scheduler
        from research.routes import _nightly_refresh

        scheduler.start_nightly_refresh(_nightly_refresh)
    except Exception as error:
        print(f"Nightly refresh not started: {error}", flush=True)
    try:
        yield
    finally:
        live_feed_hub.stop()


app = FastAPI(lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"], 
    allow_methods=["*"],
    allow_headers=["*"],
)

# Part 2 research endpoints (pair table, readiness, matrix, verdicts, periods,
# heatmap, alerts, nightly refresh). Defined in research/routes.py.
from research.routes import router as research_router

app.include_router(research_router)

BACKTESTS = {}
JOBS = {}

# Saved backtests are also written to this folder, so a finished run is still on the
# screen after the backend restarts. Each run keeps its full result plus a small
# summary file; only the summaries are read at startup.
SAVED_BACKTESTS_DIR = Path(__file__).parent / "data" / "saved_backtests"
SAVED_BACKTEST_SUMMARIES: Dict[str, dict] = {}

# Strategies take roughly 20-40 ms per candle to evaluate, spread over several CPU cores.
# 400,000 candles is about 5.5 years of M5; longer runs are refused with a clear message.
MAX_BACKTEST_CANDLES = 400000

# Which part of the candles a run uses. "tuning" is the first part, for trying settings.
# "final_check" is the last part, kept untouched so a finished setup can be tested fairly once.
DATA_PARTS = ("all", "tuning", "final_check")


class BacktestCostRequest(BaseModel):
    # None means "use this instrument's own default" (see broker/costs.py). A number is a
    # manual override for this run and is used for every instrument the run touches.
    spreadPips: Optional[float] = Field(default=None, ge=0)
    commissionPerLot: Optional[float] = Field(default=None, ge=0)
    slippagePips: Optional[float] = Field(default=None, ge=0)
    swapPerNight: float = Field(default=0.0, ge=0)


class BacktestRequest(BaseModel):
    strategyId: str
    name: Optional[str] = None
    variant: Optional[str] = None
    parameters: Dict[str, Any] = Field(default_factory=dict)
    acsLookbackDays: int = Field(default=0, ge=0, le=365)
    afterExitCandles: int = Field(default=24, ge=1, le=5000)
    dataPart: str = "all"
    finalCheckPercent: float = Field(default=20.0, ge=5, le=50)
    pairs: List[str] = Field(default_factory=lambda: ["EURUSD"])
    timeframe: str = "H1"
    historyLength: str = "Max available"
    startingBalance: float = Field(default=10000.0, gt=0)
    currency: str = "USD"
    leverage: int = 100
    riskPerTradePercent: float = Field(gt=0, le=100)
    brokerAccountType: str = "Standard"
    costs: BacktestCostRequest = Field(default_factory=BacktestCostRequest)
    applyLiveRiskRules: bool = True
    # "follows_rules": two trades a day and a daily loss stop (2% by default).
    # "all_possible": no daily cap, no loss stop (overlapping trades are still not
    # modelled; the simulator keeps one position at a time and says so).
    backtestMode: Literal["follows_rules", "all_possible"] = "follows_rules"
    maxDailyTrades: Optional[int] = Field(default=None, ge=0)
    dailyLossLimitPercent: float = Field(default=2.0, ge=0, le=100)
    exitMode: Literal["strategy", "atr_comparison"] = "strategy"


class RunAllBacktestsRequest(BacktestRequest):
    useStoredData: bool = True


class LotSizingRequest(BaseModel):
    entryPrice: float = Field(gt=0)
    stopLossPrice: float = Field(gt=0)
    riskPercent: float = Field(gt=0, le=100)
    symbol: str = "EURUSD"


# ==============================================================================
# DASHBOARD ENDPOINTS
# ==============================================================================
@app.get("/api/bot/status")
def get_bot_status():
    return {
        "state": "Stopped", 
        "uptimeSeconds": 0, 
        "activeStrategiesCount": 1, 
        "lastHeartbeat": datetime.now(timezone.utc).isoformat(),
        "version": APP_VERSION
    }


@app.get("/api/ready")
def get_ready():
    """Returns 200 only when the backend is fully ready for the UI to load.

    The UI should not start until this endpoint answers 200, because
    /api/strategies, /api/market/pairs, and the live panels all depend on
    warm_all() having run and the live feed having connected (or disconnected
    cleanly).
    """
    # Strategies must have been warmed by the lifespan handler.
    if not getattr(app.state, "strategies_warmed", False):
        raise HTTPException(status_code=503, detail="Strategies not yet warmed.")

    # The live feed must be connected or cleanly disconnected.
    feed_status = live_feed_manager.get_snapshot()
    connection_state = feed_status.get("connectionState", "Disconnected")
    if connection_state not in ("Connected", "Disconnected"):
        raise HTTPException(
            status_code=503,
            detail=(
                f"Live feed is {connection_state}; the UI should wait."
            ),
        )

    return {
        "ready": True,
        "buildVersion": APP_VERSION,
        "feedState": connection_state,
        "strategyCount": len(STRATEGY_MODULES),
        "pairs": [
            {"symbol": symbol, "displayName": PAIR_DISPLAY_NAMES.get(symbol, symbol)}
            for symbol in live_feed_hub.symbols
        ],
    }

@app.get("/api/account/summary")
def get_account_summary():
    raise HTTPException(
        status_code=503,
        detail="Broker account data is not connected; account values are unavailable.",
    )

@app.get("/api/account/facts")
def get_account_facts():
    facts = live_feed_manager.get_account_facts()
    if facts is None:
        raise HTTPException(
            status_code=503,
            detail="Broker account facts are not yet available or have become stale.",
        )
    return facts

@app.post("/api/broker/lot-size")
def get_live_lot_size(request: LotSizingRequest):
    if request.entryPrice == request.stopLossPrice:
        raise HTTPException(
            status_code=422,
            detail="Entry price and stop-loss price must be different.",
        )

    account_facts = live_feed_manager.get_account_facts()
    symbol_info = _feed_for(request.symbol).get_symbol_info()
    if account_facts is None or symbol_info is None:
        raise HTTPException(
            status_code=503,
            detail=(
                "Fresh broker account facts and complete symbol specifications "
                "are required for lot sizing."
            ),
        )

    try:
        # Keep broker/demo/live sizing fail-closed when maxExposure is unknown.
        instrument = build_ctrader_forex_spec(
            symbol_info,
            account_facts["depositAssetId"],
        )
        report = calculate_lot_size(
            account_equity=account_facts["equity"],
            risk_percent=request.riskPercent,
            entry_price=request.entryPrice,
            stop_loss_price=request.stopLossPrice,
            instrument=instrument,
        )
    except ValueError as error:
        raise HTTPException(
            status_code=503,
            detail=f"Broker lot sizing is unavailable: {error}",
        ) from error

    return asdict(report)

@app.get("/api/account/equity-curve")
def get_equity_curve(range: str = "1M"):
    raise HTTPException(
        status_code=503,
        detail="Broker equity history is not connected; account values are unavailable.",
    )

@app.get("/api/positions/open")
def get_open_positions():
    raise HTTPException(
        status_code=503,
        detail="Broker position data is not connected; open positions are unavailable.",
    )

@app.get("/api/bot/activity")
def get_activity_log(limit: int = 50):
    return []

@app.get("/api/settings")
def get_settings():
    feed_status = live_feed_manager.get_snapshot()
    return {
        "broker": {"connectionState": feed_status["connectionState"]},
        "tradingMode": "Demo",
        "security": {"username": "operator@desk"},
    }

@app.get("/api/market/pairs")
def get_pairs():
    return [
        {"symbol": symbol, "displayName": PAIR_DISPLAY_NAMES.get(symbol, symbol)}
        for symbol in live_feed_hub.symbols
    ]

@app.get("/api/market/live")
def get_live_market_data(symbol: str = "EURUSD"):
    return _feed_for(symbol).get_snapshot()

@app.get("/api/market/live/all")
def get_live_market_data_all():
    return live_feed_hub.get_all_snapshots()

@app.get("/api/market/snapshot")
def get_market_snapshot(symbol: str = "EURUSD"):
    feed = _feed_for(symbol)
    snapshot = feed.get_market_snapshot()
    if snapshot is None:
        snapshot_error = feed.get_market_snapshot_error()
        if snapshot_error is not None:
            raise HTTPException(
                status_code=503,
                detail=f"The one-minute market snapshot could not be generated: {snapshot_error}",
            )
        raise HTTPException(
            status_code=503,
            detail=(
                "The one-minute market snapshot is unavailable until the "
                "first completed report is generated from an M1 candle."
            ),
        )
    return jsonable_encoder(snapshot, custom_encoder={np.generic: lambda value: value.item()})

def _strategy_entry(strategy_id: str, name: str, is_active: bool, description: str) -> dict:
    return {
        "id": strategy_id, "name": name, "isActive": is_active, "currentVersion": "v1.0.0",
        "versions": [], "indicatorIds": [], "assignedPairs": ["EURUSD"], "fileName": "",
        "codeSnippet": "", "updatedAt": "", "parameters": [], "gradingRules": {},
        "description": description,
    }


@app.get("/api/strategies")
def get_strategies():
    entries = [
        _strategy_entry(
            "validation_trivial", "Validation Trivial", True,
            "Plumbing test only: buys every 10th candle. Not a real strategy.",
        )
    ]
    for strategy_id in STRATEGY_MODULES:
        if strategy_id in TWO_GS_STRATEGIES:
            entry = _strategy_entry(strategy_id, TWO_GS_NAMES[strategy_id], False, "2GS v1.1 strategy. Backtests are unverified.")
            entry["strategyGroup"] = "2GS"
            entry["assignedPairs"] = list(TWO_GS_STRATEGIES[strategy_id])
            entry["supportedTimeframes"] = list(TWO_GS_TIMEFRAMES[strategy_id])
            if strategy_id == "two_gs_grabber":
                entry["primaryPair"] = entry["assignedPairs"][0]
            entries.append(entry)
            continue
        variants = variants_for(strategy_id)
        default_variant = default_variant_for(strategy_id)
        description = "Built from the master strategy file. Backtests are unverified."
        if variants:
            description += f" Variants: {', '.join(variants)}; backtests use '{default_variant}'."
        entries.append(
            _strategy_entry(strategy_id, strategy_id.replace("_", " ").title(), False, description)
        )
    return entries


@app.get("/api/strategies/{strategy_id}/settings")
def get_strategy_settings(strategy_id: str):
    """The variants and the changeable settings (with their defaults) of one strategy."""
    if strategy_id == "validation_trivial":
        return {"strategyId": strategy_id, "variants": [], "defaultVariant": None, "settings": []}
    if strategy_id not in STRATEGY_MODULES:
        raise HTTPException(status_code=404, detail=f"Unknown strategy: {strategy_id}.")
    return {
        "strategyId": strategy_id,
        "variants": variants_for(strategy_id),
        "defaultVariant": default_variant_for(strategy_id),
        "settings": settings_for(strategy_id),
    }

# ==============================================================================
# REAL BACKTESTER ENDPOINTS
# ==============================================================================
_SAFE_ID_CHARACTERS = set(
    "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_."
)


def _saved_backtest_path(backtest_id: str, suffix: str = "") -> Optional[Path]:
    """The file a saved run lives in, or None when the id is not a safe file name."""
    text = str(backtest_id or "")
    if not text or any(character not in _SAFE_ID_CHARACTERS for character in text):
        return None
    if ".." in text:
        return None
    return SAVED_BACKTESTS_DIR / f"{text}{suffix}.json"


def _backtest_summary(result: dict) -> dict:
    config = result.get("config") or {}
    overview = result.get("overview") or {}
    return {
        "id": result.get("id"),
        "name": result.get("name"),
        "createdAt": result.get("createdAt"),
        "strategyId": config.get("strategyId"),
        "strategyName": result.get("strategyName"),
        "pairs": config.get("pairs"),
        "timeframe": config.get("timeframe"),
        "historyLength": config.get("historyLength"),
        "currency": config.get("currency"),
        "startingBalance": config.get("startingBalance"),
        "kind": result.get("kind", "single"),
        "netProfit": overview.get("netProfit"),
        "netReturnPercent": overview.get("netReturnPercent"),
        "winRate": overview.get("winRate"),
        "profitFactor": overview.get("profitFactor", overview.get("profitFactorR", 0)),
        "maxDrawdownPercent": overview.get("maxDrawdownPercent"),
        "expectancyR": overview.get("expectancyR"),
        "totalTrades": overview.get("totalTrades"),
    }


def _is_finished_backtest(result: Any) -> bool:
    """True for a complete result (not a test stub); only those are written to disk."""
    return (
        isinstance(result, dict)
        and isinstance(result.get("config"), dict)
        and isinstance(result.get("overview"), dict)
        and bool(result.get("createdAt"))
    )


def _save_backtest(result: dict) -> None:
    """Remember a finished run in memory and on disk so it survives a restart."""
    if not _is_finished_backtest(result):
        return
    summary = _backtest_summary(result)
    SAVED_BACKTEST_SUMMARIES[str(summary["id"])] = summary
    full_path = _saved_backtest_path(summary["id"])
    summary_path = _saved_backtest_path(summary["id"], ".summary")
    if full_path is None or summary_path is None:
        return
    try:
        SAVED_BACKTESTS_DIR.mkdir(parents=True, exist_ok=True)
        full_path.write_text(
            json.dumps(jsonable_encoder(result)), encoding="utf-8"
        )
        summary_path.write_text(json.dumps(summary), encoding="utf-8")
    except Exception as error:  # the run still stays in memory for this session
        print(
            f"Could not save backtest {summary['id']} to {SAVED_BACKTESTS_DIR}: "
            f"{type(error).__name__}: {error}",
            flush=True,
        )


def _load_saved_backtest_summaries() -> None:
    """Read the small summary file of every run saved by an earlier backend."""
    if not SAVED_BACKTESTS_DIR.is_dir():
        return
    for path in sorted(SAVED_BACKTESTS_DIR.glob("*.summary.json")):
        try:
            summary = json.loads(path.read_text(encoding="utf-8"))
        except Exception as error:
            print(
                f"Could not read saved backtest summary {path.name}: "
                f"{type(error).__name__}: {error}",
                flush=True,
            )
            continue
        backtest_id = str(summary.get("id") or "")
        if backtest_id and _saved_backtest_path(backtest_id) is not None:
            SAVED_BACKTEST_SUMMARIES[backtest_id] = summary


def _get_backtest(backtest_id: str) -> Optional[dict]:
    """A run from memory, or read back from disk after a restart."""
    result = BACKTESTS.get(backtest_id)
    if result is not None:
        return result
    path = _saved_backtest_path(backtest_id)
    if path is None or not path.is_file():
        return None
    try:
        result = json.loads(path.read_text(encoding="utf-8"))
    except Exception as error:
        print(
            f"Could not read saved backtest {path.name}: "
            f"{type(error).__name__}: {error}",
            flush=True,
        )
        return None
    BACKTESTS[backtest_id] = result
    return result


_load_saved_backtest_summaries()


@app.get("/api/backtests")
def get_saved_backtests():
    """Every run saved on this computer, newest first."""
    summaries = list(SAVED_BACKTEST_SUMMARIES.values())
    known = {summary.get("id") for summary in summaries}
    for backtest_id, result in BACKTESTS.items():
        if backtest_id not in known and _is_finished_backtest(result):
            summaries.append(_backtest_summary(result))
    summaries.sort(
        key=lambda summary: str(summary.get("createdAt") or ""),
        reverse=True,
    )
    return summaries

class ProgressStrategy:
    """Wraps a strategy so the job can report progress and be cancelled.

    It forwards every call to the real strategy unchanged; it only counts candles.
    """

    def __init__(
        self,
        inner,
        total_candles,
        job,
        start_percent=0,
        label="Replaying candles",
        progress_offset=0.0,
        progress_scale=100.0,
        progress_prefix="",
    ):
        self._start = start_percent
        self._label = label
        self._inner = inner
        self._total = max(int(total_candles), 1)
        self._job = job
        self._seen = 0
        self._progress_offset = progress_offset
        self._progress_scale = progress_scale
        self._progress_prefix = progress_prefix
        self.name = inner.name
        self.timeframe = inner.timeframe
        self.symbols = inner.symbols
        self.needs_candles = getattr(inner, "needs_candles", True)
        self.close_exit = getattr(inner, "close_exit", None)
        self.trailing_stop = getattr(inner, "trailing_stop", None)
        self.allow_entry = getattr(inner, "allow_entry", None)

    def on_bar(self, ctx):
        if self._job.get("_cancel"):
            raise BacktestCancelled()
        self._seen += 1
        if self._seen % 20 == 0 or self._seen == self._total:
            span = 99 - self._start
            local_percent = self._start + span * self._seen / self._total
            self._job["progressPercent"] = min(
                99,
                int(self._progress_offset + self._progress_scale * local_percent / 100),
            )
            step = f"{self._label} {self._seen:,} of {self._total:,}"
            self._job["currentStep"] = (
                f"{self._progress_prefix}: {step}" if self._progress_prefix else step
            )
        return self._inner.on_bar(ctx)


def _public_job(job: dict) -> dict:
    return {key: value for key, value in job.items() if not key.startswith("_")}


def _run_name(req: "BacktestRequest", strategy, changed: Dict[str, object]) -> str:
    """The name typed by the person, or one that says what was run so saved runs can be told apart."""
    typed = (req.name or "").strip()
    if typed:
        return typed[:120]
    parts = [req.strategyId]
    variant = getattr(strategy, "variant", None)
    if variant:
        parts.append(str(variant))
    if changed:
        parts.append(describe_changes(changed))
    if req.exitMode == "atr_comparison":
        parts.append("ATR comparison")
    if req.dataPart == "tuning":
        parts.append("tuning part")
    elif req.dataPart == "final_check":
        parts.append("FINAL CHECK")
    return " · ".join(parts)[:120]


def _refresh_candles(symbol: str, job: dict, progress_prefix: str = "") -> None:
    step = f"Refreshing {symbol} history from cTrader..."
    job["currentStep"] = f"{progress_prefix}: {step}" if progress_prefix else step
    command = [
        sys.executable,
        "-m",
        "data.downloader",
        "sync",
        "--only",
        symbol,
    ]
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as output:
        process = subprocess.Popen(
            command,
            cwd=Path(__file__).parent,
            stdout=output,
            stderr=subprocess.STDOUT,
            text=True,
        )
        started = time.monotonic()
        while process.poll() is None:
            if job.get("_cancel"):
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise BacktestCancelled()
            if time.monotonic() - started > 1200:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                raise RuntimeError("cTrader history refresh exceeded the 20-minute limit.")
            time.sleep(0.25)
        if process.returncode != 0:
            output.seek(max(0, output.tell() - 2000))
            detail = output.read().strip()
            raise RuntimeError(
                f"cTrader history refresh failed with exit code {process.returncode}."
                + (f" {detail}" if detail else "")
            )


def _load_backtest_candles(
    req: "BacktestRequest",
    symbol: str,
    job: dict,
    refresh_history: bool = True,
    progress_prefix: str = "",
):
    years = {"1y": 1, "2y": 2, "5y": 5, "10y": 10}
    if req.strategyId == "validation_trivial":
        data_file = Path(__file__).parent / "data" / "EURUSD_H1.parquet"
        if not data_file.exists():
            raise RuntimeError(f"Local candle data not found: {data_file.name}")
        frame = pd.read_parquet(data_file)
    else:
        if refresh_history:
            _refresh_candles(symbol, job, progress_prefix)
        else:
            job["currentStep"] = (
                f"{progress_prefix}: Using stored {symbol} candles"
                if progress_prefix
                else f"Using stored {symbol} candles"
            )
        if job.get("_cancel"):
            raise BacktestCancelled()
        if bar_store.load_m1(symbol).empty:
            raise RuntimeError(
                f"No {symbol} candles were returned by cTrader. Check symbol availability and data access."
            )
        try:
            frame = bar_store.load_candles(symbol, req.timeframe.upper())
        except ValueError as error:
            raise RuntimeError(str(error)) from error

    if req.historyLength in years:
        time_column = "time" if "time" in frame.columns else "timestamp"
        timestamps = pd.to_datetime(frame[time_column], utc=True, errors="coerce")
        latest_time = timestamps.max()
        cutoff = latest_time - pd.Timedelta(days=365 * years[req.historyLength])
        if timestamps.min() > cutoff + pd.Timedelta(days=1):
            raise RuntimeError(
                f"The local data does not contain the requested {req.historyLength} history."
            )
        frame = frame.loc[timestamps >= cutoff].reset_index(drop=True)

    if req.dataPart != "all":
        split = int(len(frame) * (100 - req.finalCheckPercent) / 100)
        if split < 1 or split >= len(frame):
            raise RuntimeError("Not enough candles to split into tuning and final-check parts.")
        frame = frame.iloc[:split] if req.dataPart == "tuning" else frame.iloc[split:]
        frame = frame.reset_index(drop=True)

    if len(frame) > MAX_BACKTEST_CANDLES:
        raise RuntimeError(
            f"This run would replay {len(frame):,} candles; the current limit is "
            f"{MAX_BACKTEST_CANDLES:,}."
        )

    data_quality = inspect_candle_data(frame, req.timeframe)
    if data_quality.has_errors:
        raise RuntimeError(
            "Candle data has structural quality errors; simulation was not run: "
            + data_quality.summary
        )
    return frame, data_quality


def _backtest_broker_inputs(symbol: str, use_stored_data: bool):
    manager = _feed_for(symbol)
    reference = manager if symbol == "EURUSD" else _feed_for("EURUSD")
    symbol_info = manager.get_symbol_info()
    eurusd_info = symbol_info if symbol == "EURUSD" else reference.get_symbol_info()
    account_facts = live_feed_manager.get_account_facts()
    deposit_asset_id = account_facts.get("depositAssetId") if account_facts is not None else None
    used_cache = False
    if use_stored_data:
        if symbol_info is None:
            symbol_info = manager.get_stored_backtest_symbol_info()
            used_cache |= symbol_info is not None
        if eurusd_info is None:
            eurusd_info = symbol_info if symbol == "EURUSD" else reference.get_stored_backtest_symbol_info()
            used_cache |= eurusd_info is not None
        if deposit_asset_id is None:
            deposit_asset_id = live_feed_manager.get_stored_backtest_deposit_asset_id()
            used_cache |= deposit_asset_id is not None
    return symbol_info, eurusd_info, deposit_asset_id, used_cache


def _backtest_broker_ready(symbol: str, use_stored_data: bool) -> bool:
    inputs = _backtest_broker_inputs(symbol, use_stored_data)
    return all(value is not None for value in inputs[:3])


def _simulator_config(
    req: "BacktestRequest",
    symbol: str,
) -> Tuple[SimulatorConfig, Optional[str]]:
    apply_live_risk_rules = getattr(req, "applyLiveRiskRules", True)
    mode = getattr(req, "backtestMode", "follows_rules")
    two_gs_limits = req.strategyId in TWO_GS_STRATEGIES and mode == "follows_rules" and apply_live_risk_rules
    if mode == "all_possible":
        apply_live_risk_rules = False
        daily_trade_cap = None
        daily_loss_limit = None
    else:
        # The live tier already enforces two trades and the daily loss stop. When
        # it is switched off, only an explicitly supplied cap is used, so OFF
        # keeps the old behaviour and existing results do not change.
        daily_trade_cap = 2 if apply_live_risk_rules else getattr(req, "maxDailyTrades", None)
        daily_loss_limit = getattr(req, "dailyLossLimitPercent", 2.0) if apply_live_risk_rules else None
    if req.strategyId in TWO_GS_STRATEGIES:
        apply_live_risk_rules = False
        if two_gs_limits:
            daily_trade_cap = None
            daily_loss_limit = min(2.0, req.dailyLossLimitPercent)
    if req.strategyId == "validation_trivial":
        costs = resolve_costs(
            "EURUSD",
            0.0001,
            req.costs.spreadPips,
            req.costs.commissionPerLot,
            req.costs.slippagePips,
        )
        return (
            SimulatorConfig(
                spread_pips=costs.spread_pips,
                commission_per_lot_per_side=costs.commission_per_lot_per_side,
                slippage_pips=costs.slippage_pips,
                exit_mode=req.exitMode,
                apply_live_risk_rules=apply_live_risk_rules,
                max_daily_trades=daily_trade_cap,
                daily_loss_limit_percent=daily_loss_limit,
            ),
            None,
        )

    symbol_info, eurusd_info, deposit_asset_id, used_cache = _backtest_broker_inputs(
        symbol, getattr(req, "useStoredData", req.strategyId in TWO_GS_STRATEGIES)
    )
    missing = []
    if deposit_asset_id is None:
        missing.append("account deposit currency")
    if symbol_info is None:
        missing.append(f"{symbol} specifications")
    if symbol != "EURUSD" and eurusd_info is None:
        missing.append("EURUSD currency reference specifications")
    if missing:
        raise RuntimeError("cTrader is missing " + ", ".join(missing) + ".")
    _validate_backtest_currency_asset_ids(
        symbol,
        symbol_info,
        deposit_asset_id,
        eurusd_info=eurusd_info,
    )
    conversion_spec = USD_CONVERSION_SPECS.get(symbol.upper())
    try:
        broker_spec = build_ctrader_forex_spec(
            symbol_info,
            deposit_asset_id,
            allow_undocumented_maximum_exposure_for_backtest=True,
            allow_quote_currency_mismatch_for_backtest=conversion_spec is not None,
        )
    except ValueError as error:
        raise RuntimeError(
            f"Cannot safely calculate {symbol} trade value from cTrader specifications: {error}"
        ) from error

    pip_position = getattr(symbol_info, "pip_position", None)
    if (
        isinstance(pip_position, bool)
        or not isinstance(pip_position, int)
        or pip_position < 0
    ):
        raise RuntimeError(
            f"cTrader pip position is missing or invalid for {symbol}."
        )
    pip_size = 10.0 ** (-pip_position)
    volume_fields = (
        broker_spec.lot_size_cents,
        broker_spec.minimum_volume_cents,
        broker_spec.volume_step_cents,
        broker_spec.maximum_volume_cents,
    )
    if (
        any(value is None or value <= 0 for value in volume_fields)
        or broker_spec.price_value_per_lot is None
        or pip_size <= 0
    ):
        raise RuntimeError(f"cTrader returned invalid contract values for {symbol}.")

    conversion_rate_at, conversion_details = _build_usd_conversion_rate_lookup(symbol)
    costs = resolve_costs(
        symbol,
        pip_size,
        req.costs.spreadPips,
        req.costs.commissionPerLot,
        req.costs.slippagePips,
    )
    config = SimulatorConfig(
        pip_size=pip_size,
        pip_value_per_lot=broker_spec.price_value_per_lot * pip_size,
        spread_pips=costs.spread_pips,
        normal_spread_pips=default_spread_pips(symbol, pip_size),
        commission_per_lot_per_side=costs.commission_per_lot_per_side,
        slippage_pips=costs.slippage_pips,
        minimum_lots=broker_spec.minimum_volume_cents / broker_spec.lot_size_cents,
        lot_step=broker_spec.volume_step_cents / broker_spec.lot_size_cents,
        maximum_lots=broker_spec.maximum_volume_cents / broker_spec.lot_size_cents,
        exit_mode=req.exitMode,
        apply_live_risk_rules=apply_live_risk_rules,
        max_daily_trades=daily_trade_cap,
        daily_loss_limit_percent=daily_loss_limit,
        max_session_trades=min(2, req.maxDailyTrades or 2) if two_gs_limits else None,
        max_session_loss_r=float(req.parameters.get("max_session_loss_R", 2.0)) if two_gs_limits else None,
        max_daily_losing_trades=2 if two_gs_limits else None,
        quote_to_usd_rate_at=conversion_rate_at,
        quote_currency=(
            conversion_spec["quoteCurrency"] if conversion_spec is not None else "USD"
        ),
        conversion_symbol=(
            conversion_spec["symbol"] if conversion_spec is not None else None
        ),
        conversion_operation=(
            conversion_spec["operation"] if conversion_spec is not None else None
        ),
        conversion_rate_timing=(
            conversion_details["rateTiming"] if conversion_details is not None else None
        ),
    )
    max_exposure_note = (
        "The broker's maxExposure limit was NOT applied in this backtest because "
        "its unit is not documented. Sizes were limited by maxVolume and the "
        "risk rules only."
        if getattr(symbol_info, "maximum_exposure_cents", None) is not None
        else None
    )
    if used_cache:
        cache_note = "Stored-candle replay used previously received cTrader sizing or currency metadata for this account and environment."
        max_exposure_note = f"{max_exposure_note} {cache_note}" if max_exposure_note else cache_note
    return config, max_exposure_note


def _validate_backtest_currency_asset_ids(
    symbol: str,
    symbol_info,
    deposit_asset_id,
    eurusd_info=None,
) -> None:
    normalized_symbol = symbol.upper()
    if eurusd_info is None:
        eurusd_info = symbol_info if normalized_symbol == "EURUSD" else _feed_for("EURUSD").get_symbol_info()
    if eurusd_info is None:
        raise RuntimeError(
            f"Cannot safely run {normalized_symbol}: live EURUSD base and quote "
            "asset IDs are not available, so the currency check cannot be made."
        )

    reference_base_asset_id = getattr(eurusd_info, "base_asset_id", None)
    reference_quote_asset_id = getattr(eurusd_info, "quote_asset_id", None)
    if any(
        isinstance(asset_id, bool)
        or not isinstance(asset_id, int)
        or asset_id <= 0
        for asset_id in (reference_base_asset_id, reference_quote_asset_id)
    ):
        raise RuntimeError(
            f"Cannot safely run {normalized_symbol}: live EURUSD base and quote "
            "asset IDs are missing or invalid, so the currency check cannot be made."
        )

    if (
        isinstance(deposit_asset_id, bool)
        or not isinstance(deposit_asset_id, int)
        or deposit_asset_id <= 0
    ):
        raise RuntimeError(
            f"Cannot safely run {normalized_symbol}: the live account deposit "
            "asset ID is missing or invalid."
        )
    if deposit_asset_id != reference_quote_asset_id:
        raise RuntimeError(
            f"Cannot safely run {normalized_symbol}: the account deposit asset ID "
            f"{deposit_asset_id} does not match the live EURUSD quote asset ID "
            f"{reference_quote_asset_id}; USD conversion would be unsafe."
        )

    if normalized_symbol not in USD_QUOTED_BACKTEST_SYMBOLS and normalized_symbol != "DAX":
        return

    symbol_quote_asset_id = getattr(symbol_info, "quote_asset_id", None)
    if (
        isinstance(symbol_quote_asset_id, bool)
        or not isinstance(symbol_quote_asset_id, int)
        or symbol_quote_asset_id <= 0
    ):
        raise RuntimeError(
            f"Cannot safely run {normalized_symbol}: its cTrader quote asset ID "
            "is missing or invalid, so it cannot be checked against live EURUSD."
        )

    if normalized_symbol == "DAX":
        expected_asset_id = reference_base_asset_id
        expected_currency = "EUR"
        reference_side = "base"
    else:
        expected_asset_id = reference_quote_asset_id
        expected_currency = "USD"
        reference_side = "quote"

    if symbol_quote_asset_id != expected_asset_id:
        raise RuntimeError(
            f"Cannot safely run {normalized_symbol}: its cTrader quote asset ID "
            f"{symbol_quote_asset_id} does not match the live EURUSD {reference_side} "
            f"asset ID {expected_asset_id} ({expected_currency} reference)."
        )


def _run_backtest_job(job, result_id, started_at, req, strategy, run_name, changed):
    try:
        symbol = req.pairs[0].upper()
        df, data_quality = _load_backtest_candles(
            req, symbol, job, refresh_history=req.strategyId not in TWO_GS_STRATEGIES
        )
        if job.get("_cancel"):
            raise BacktestCancelled()
        config, max_exposure_note = _simulator_config(req, symbol)
        _simulate_and_store(
            job, result_id, started_at, req, strategy, df, data_quality,
            run_name, changed, config, max_exposure_note,
        )
    except BacktestCancelled:
        pass  # the cancel route already marked the job as cancelled
    except Exception as error:  # reported on the screen instead of failing silently
        if not job.get("_cancel"):
            job["status"] = "failed"
            job["currentStep"] = f"Backtest failed: {type(error).__name__}: {error}"[:300]


@app.post("/api/backtests/run")
def start_backtest(req: BacktestRequest):
    job_id = str(uuid.uuid4())
    result_id = f"bt-run-{uuid.uuid4()}"
    started_at = datetime.now(timezone.utc)

    if req.strategyId != "validation_trivial" and req.strategyId not in STRATEGY_MODULES:
        raise HTTPException(status_code=400, detail=f"Unknown strategy: {req.strategyId}.")
    symbols = [pair.strip().upper() for pair in req.pairs]
    if len(symbols) != 1:
        raise HTTPException(
            status_code=400,
            detail="Run one instrument per backtest. Select only one symbol.",
        )
    symbol = symbols[0]
    if symbol not in BACKTEST_INSTRUMENTS:
        raise HTTPException(
            status_code=400,
            detail=(
                "Backtesting is currently available for "
                f"{', '.join(BACKTEST_INSTRUMENTS)}."
            ),
        )
    designed_pairs = TWO_GS_STRATEGIES.get(req.strategyId)
    if designed_pairs and symbol not in designed_pairs:
        raise HTTPException(status_code=400, detail=f"Select one of: {', '.join(designed_pairs)}.")
    if req.strategyId == "validation_trivial" and symbol != "EURUSD":
        raise HTTPException(
            status_code=400,
            detail="validation_trivial is a EURUSD-only simulator test strategy.",
        )
    if req.strategyId == "validation_trivial" and req.timeframe.upper() != "H1":
        raise HTTPException(status_code=400, detail="validation_trivial supports H1 data only.")
    if req.currency.upper() != "USD":
        raise HTTPException(status_code=400, detail="This prototype reports account values in USD.")
    if req.costs.swapPerNight != 0:
        raise HTTPException(
            status_code=400,
            detail="Overnight swap is not modeled; set swapPerNight to 0.",
        )
    if req.dataPart not in DATA_PARTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown data part '{req.dataPart}'. Choose one of: {', '.join(DATA_PARTS)}.",
        )
    try:
        changed = clean_parameters(req.strategyId, req.parameters)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    years = {
        "1y": 1,
        "2y": 2,
        "5y": 5,
        "10y": 10,
    }
    if req.historyLength != "Max available" and req.historyLength not in years:
        raise HTTPException(status_code=400, detail="Unsupported history length.")

    if req.strategyId == "validation_trivial":
        strategy = ValidationTrivial()
    else:
        try:
            strategy = build_strategy(req.strategyId, req.timeframe, req.variant, symbol)
        except ValueError as error:
            raise HTTPException(status_code=400, detail=str(error)) from error
        if changed:
            strategy.parameters = dict(changed)

    run_name = _run_name(req, strategy, changed)
    job = {
        "jobId": job_id,
        "status": "running",
        "progressPercent": 0,
        "currentStep": "Queued: waiting to refresh cTrader history",
        "startedAt": started_at.isoformat(),
    }
    JOBS[job_id] = job
    threading.Thread(
        target=_run_backtest_job,
        args=(job, result_id, started_at, req, strategy, run_name, changed),
        daemon=True,
    ).start()
    return _public_job(job)


def _simulate_and_store(
    job, result_id, started_at, req, strategy, df, data_quality, run_name, changed, config,
    max_exposure_note: Optional[str] = None, include_pool_inputs: bool = False,
    mark_job_complete: bool = True, progress_offset: float = 0.0,
    progress_scale: float = 100.0, progress_prefix: str = "",
):
    symbol = req.pairs[0].upper()
    replay = None
    prepare = getattr(strategy, "prepare", None)
    if prepare is not None:
        job["currentStep"] = "Preparing closed-candle strategy signals"
        prepare(df)
    progress_strategy = ProgressStrategy(
        strategy, len(df), job, progress_offset=progress_offset,
        progress_scale=progress_scale, progress_prefix=progress_prefix,
    )
    if isinstance(strategy, EvaluateStrategy):
        # Find every signal first, on several CPU cores (0-90%), then replay them (90-99%).
        replay = PrecomputedSignals(strategy.name, strategy.timeframe, strategy.symbols)
        progress_strategy = ProgressStrategy(
            replay, len(df), job, start_percent=90, label="Replaying trades, candle",
            progress_offset=progress_offset, progress_scale=progress_scale,
            progress_prefix=progress_prefix,
        )
    sim = BacktestSimulator(
        df=df,
        strategy=progress_strategy,
        starting_balance=req.startingBalance,
        risk_percent=(min(req.riskPerTradePercent, 1.0) if req.strategyId in TWO_GS_STRATEGIES else req.riskPerTradePercent),
        symbol=symbol,
        config=config,
    )
    if replay is not None:
        workers = default_worker_count()

        def report_search(done, total):
            local_percent = 90 * done / total
            job["progressPercent"] = int(
                progress_offset + progress_scale * local_percent / 100
            )
            step = f"Finding signals: part {done} of {total} ({workers} CPU cores)"
            job["currentStep"] = (
                f"{progress_prefix}: {step}" if progress_prefix else step
            )

        job["currentStep"] = (
            f"{progress_prefix}: Finding signals on {workers} CPU cores..."
            if progress_prefix
            else f"Finding signals on {workers} CPU cores..."
        )
        replay.signals = find_signals(
            sim.df,
            strategy.name,
            strategy.timeframe,
            strategy.variant,
            strategy.symbols[0],
            workers=workers,
            on_progress=report_search,
            should_cancel=lambda: bool(job.get("_cancel")),
            parameters=changed or None,
            acs_lookback_days=req.acsLookbackDays,
        )
    backtest = sim.run()
    signals_by_time = replay.signals if replay is not None else getattr(getattr(strategy, "replay", None), "signals", {})

    # Fill the analysis tabs (market conditions, MAE/MFE, stop/target grid, grades, robustness).
    # A failure here must never lose the backtest itself, so it is reported instead of raised.
    job["progressPercent"] = int(progress_offset + progress_scale * 0.99)
    job["currentStep"] = (
        f"{progress_prefix}: Analysing trades..."
        if progress_prefix
        else "Analysing trades..."
    )
    try:
        analysis = analyse_backtest(
            backtest.trades,
            signals_by_time,
            sim.df,
            sim._atr_values,
            sim.timeframe,
            config,
            req.startingBalance,
            req.riskPerTradePercent,
            acs_lookback_days=req.acsLookbackDays,
            after_exit_candles=req.afterExitCandles,
            include_pooled_inputs=include_pool_inputs,
        )
    except Exception as error:
        analysis = empty_analysis()
        analysis["assumptions"] = [
            f"Trade analysis could not be completed: {type(error).__name__}: {error}"
        ]

    pooled_trade_inputs = analysis.pop("pooledTradeInputs", [])
    formatted_trades = []
    for trade in backtest.trades:
        details = analysis["tradeDetails"].get(trade.id, {})
        signal = (
            signals_by_time.get(trade.signal_time)
            if trade.signal_time is not None
            else None
        )
        signal_reasons = [
            reason.strip()
            for reason in (signal.confluence_reasons if signal is not None else [])
            if isinstance(reason, str) and reason.strip()
        ]
        formatted_trades.append(
            {
                "id": trade.id,
                "pair": trade.symbol,
                "direction": trade.direction.value,
                "setupGrade": details.get("setupGrade", "N/A"),
                "entryPrice": trade.entry_price,
                "exitPrice": trade.exit_price,
                "stopLoss": trade.sl_price,
                "takeProfit": trade.tp_price,
                **({"targetPrices": trade.target_prices} if trade.target_prices else {}),
                "sizeLots": trade.size_lots,
                "pnl": round(trade.pnl, 2),
                "rMultiple": round(trade.r_multiple, 2),
                "openedAt": trade.entry_time.isoformat(),
                "closedAt": trade.exit_time.isoformat(),
                "durationMinutes": int((trade.exit_time - trade.entry_time).total_seconds() / 60),
                "currency": "USD",
                "conversionSymbol": config.conversion_symbol,
                "entryConversionRate": (
                    round(trade.entry_conversion_rate, 8)
                    if trade.entry_conversion_rate is not None
                    else None
                ),
                "exitConversionRate": (
                    round(trade.exit_conversion_rate, 8)
                    if trade.exit_conversion_rate is not None
                    else None
                ),
                "strategyId": req.strategyId,
                "strategyName": strategy.name,
                "signalReason": "; ".join(signal_reasons) if signal_reasons else None,
                "signalTime": (
                    trade.signal_time.isoformat()
                    if trade.signal_time is not None
                    else None
                ),
                "marketConditions": details.get("marketConditions", {}),
                "notes": trade.exit_reason,
                "exitReason": trade.exit_reason,
                **({"entryFills": [
                    {"time": timestamp.isoformat(), "price": price, "sizeLots": lots}
                    for timestamp, price, lots in trade.entry_fills
                ]} if trade.entry_fills else {}),
                **({"exitFills": [
                    {
                        "reason": fill.reason,
                        "time": fill.time.isoformat(),
                        "price": fill.price,
                        "sizeLots": fill.size_lots,
                        "pnl": round(fill.pnl, 2),
                    }
                    for fill in trade.exit_fills
                ]} if trade.exit_fills else {}),
                "tags": [],
                "maeR": details.get("maeR", 0.0),
                "mfeR": details.get("mfeR", 0.0),
                "commission": round(trade.commission, 2),
                "swap": 0.0,
            }
        )

    daily_returns = [point["return_percent"] for point in backtest.daily_equity]
    daily_std = float(pd.Series(daily_returns).std()) if len(daily_returns) > 1 else 0.0
    sharpe_ratio = (
        float(pd.Series(daily_returns).mean()) / daily_std * (252 ** 0.5)
        if daily_std > 0
        else 0.0
    )
    peak_equity = req.startingBalance
    peak_time = backtest.equity_curve[0]["time"]
    drawdown_start = None
    max_drawdown_amount = 0.0
    recovery_time_days = 0
    losing_streak = 0
    longest_losing_streak = 0
    for point in backtest.equity_curve:
        max_drawdown_amount = max(max_drawdown_amount, peak_equity - point["equity"])
        if point["equity"] >= peak_equity:
            if drawdown_start is not None:
                recovery_time_days = max(
                    recovery_time_days,
                    (point["time"] - drawdown_start).days,
                )
                drawdown_start = None
            peak_equity = point["equity"]
            peak_time = point["time"]
        elif drawdown_start is None:
            drawdown_start = peak_time
    if drawdown_start is not None:
        recovery_time_days = max(
            recovery_time_days,
            (backtest.equity_curve[-1]["time"] - drawdown_start).days,
        )
    for trade in backtest.trades:
        if trade.pnl < 0:
            losing_streak += 1
            longest_losing_streak = max(longest_losing_streak, losing_streak)
        else:
            losing_streak = 0

    extra_assumptions = []
    conversion_skips = [
        skipped
        for skipped in backtest.skipped_signals
        if skipped.get("reason") == "missing_conversion_rate"
    ]
    if conversion_skips:
        extra_assumptions.append(
            f"{len(conversion_skips)} trade signal(s) were skipped because no completed "
            f"{config.conversion_symbol} M1 conversion candle was available at or before "
            "entry time; no conversion rate was guessed."
        )
    if max_exposure_note:
        extra_assumptions.append(max_exposure_note)
    extra_assumptions.extend(getattr(getattr(strategy, "replay", None), "assumptions", ()))
    if req.strategyId in TWO_GS_STRATEGIES:
        extra_assumptions.append("2GS risk per trade is capped at 1%. Correlated instruments are replayed separately; combined exposure is unavailable.")
    if changed:
        extra_assumptions.append(f"Strategy settings changed from defaults: {describe_changes(changed)}.")
    if req.dataPart == "tuning":
        extra_assumptions.append(
            f"Tuning part only: the first {100 - req.finalCheckPercent:g}% of the candles. "
            "The last part was left untouched for a final check."
        )
    elif req.dataPart == "final_check":
        extra_assumptions.append(
            f"FINAL CHECK: only the last {req.finalCheckPercent:g}% of the candles. "
            "Do not keep changing settings after looking at this result."
        )

    instrument_name = PAIR_DISPLAY_NAMES.get(symbol, symbol)
    currency_conversion = (
        {
            "quoteCurrency": config.quote_currency,
            "accountCurrency": "USD",
            "symbol": config.conversion_symbol,
            "operation": config.conversion_operation,
            "rateTiming": config.conversion_rate_timing,
            "sizingRateTime": "entry",
            "unrealizedEquityRateTime": "each bar close",
            "realizedPnlRateTime": "exit",
            "commissionCurrency": "USD",
        }
        if config.quote_to_usd_rate_at is not None
        else None
    )
    instrument_assumption = f"Instrument: {instrument_name} ({symbol})."
    conversion_assumption = (
        (
            f"Currency conversion: {config.quote_currency} to USD using "
            f"{config.conversion_symbol} ({config.conversion_operation}); the last completed "
            f"M1 close at or before each event is used. Sizing uses the entry rate, unrealized "
            "equity uses each bar's rate, realized P/L uses the exit rate, and commission "
            "remains in USD."
        )
        if config.quote_to_usd_rate_at is not None
        else "Currency conversion: none; the instrument quote currency matches the USD account."
    )

    wins = [trade for trade in backtest.trades if trade.pnl > 0]
    losses = [trade for trade in backtest.trades if trade.pnl < 0]
    result = {
        "id": result_id,
        "name": run_name,
        "strategyName": strategy.name,
        "createdAt": started_at.isoformat(),
        "prototypeStatus": "unverified",
        "assumptions": [instrument_assumption, conversion_assumption]
        + [
            line
            for line in backtest.assumptions
            if "are not implemented" not in line
        ]
        + extra_assumptions
        + analysis["assumptions"]
        + [
            f"Data quality ({data_quality.status}): {data_quality.summary}",
            (
                "Candles were refreshed incrementally from the cTrader environment configured locally "
                "before this run. The downloader rechecks a recent overlap to repair gaps; it does not "
                "download the full history again."
                if req.strategyId != "validation_trivial"
                else "validation_trivial uses the local simulator-test dataset, not broker history."
            ),
            (
                "Position sizing uses current cTrader contract/volume specifications. USD-quoted "
                "instruments use those quote values directly; USDJPY and DAX use the documented "
                "stored-candle conversion above. Starting balance, spread, commission, and slippage "
                "remain the values selected for this run; historical variable costs, swaps, and margin "
                "are not modeled."
                if req.strategyId != "validation_trivial"
                else "This simulator-test strategy uses prototype EURUSD sizing values."
            ),
            (
                "Exit levels follow each strategy's selected fixed, structural, or average-candle-size "
                "rules."
                if req.exitMode == "strategy"
                else "Exit levels use the simulator's ATR(14) comparison mode, overriding strategy exits."
            ),
        ],
        "dataQuality": data_quality.to_dict(),
        "config": {
            "id": result_id,
            "name": run_name,
            "strategyId": req.strategyId,
            "instrumentName": instrument_name,
            "variant": getattr(strategy, "variant", None),
            "parameters": changed,
            "acsLookbackDays": req.acsLookbackDays,
            "afterExitCandles": req.afterExitCandles,
            "dataPart": req.dataPart,
            "finalCheckPercent": req.finalCheckPercent,
            "pairs": [symbol],
            "quoteCurrency": config.quote_currency,
            "currencyConversion": currency_conversion,
            "timeframe": req.timeframe.upper(),
            "historyLength": req.historyLength,
            "startingBalance": req.startingBalance,
            "currency": "USD",
            "leverage": req.leverage,
            "riskPerTradePercent": req.riskPerTradePercent,
            "applyLiveRiskRules": config.apply_live_risk_rules,
            "replayRiskLimits": {
                "max_daily_trades": config.max_daily_trades,
                "daily_loss_limit_percent": config.daily_loss_limit_percent,
                "max_session_trades": config.max_session_trades,
                "max_session_loss_r": config.max_session_loss_r,
                "max_daily_losing_trades": config.max_daily_losing_trades,
            },
            "exitMode": req.exitMode,
            "executionSpec": (
                None
                if req.strategyId == "validation_trivial"
                else execution_spec_from_config(symbol, config)
            ),
            "brokerAccountType": req.brokerAccountType,
            "costs": {
                "spreadPips": config.spread_pips,
                "commissionPerLot": config.commission_per_lot_per_side,
                "slippagePips": config.slippage_pips,
                "swapPerNight": 0,
            },
        },
        "overview": {
            "totalTrades": backtest.total_trades,
            "wins": backtest.wins,
            "losses": backtest.losses,
            "winRate": round(backtest.win_rate, 1),
            "netProfit": round(backtest.net_profit, 2),
            "netReturnPercent": round(backtest.return_percent, 2),
            "expectancyR": round(backtest.expectancy_r, 2),
            "profitFactor": round(backtest.profit_factor or 0, 2),
            "avgWin": round(sum(trade.pnl for trade in wins) / len(wins), 2) if wins else 0,
            "avgLoss": round(sum(trade.pnl for trade in losses) / len(losses), 2) if losses else 0,
            "maxDrawdownPercent": round(backtest.max_drawdown_percent, 2),
            "maxDrawdownAmount": round(max_drawdown_amount, 2),
            "longestLosingStreak": longest_losing_streak,
            "recoveryTimeDays": recovery_time_days,
            "sharpeRatio": round(sharpe_ratio, 2),
            "finalBalance": round(backtest.final_balance, 2),
            "equityCurve": [
                {
                    "date": point["time"].isoformat(),
                    "equity": round(point["equity"], 2),
                    "drawdownPercent": round(point["drawdown_percent"], 2),
                }
                for point in backtest.equity_curve
            ],
        },
        "trades": formatted_trades,
        "skippedSignals": [
            {
                "signalTime": skipped["signal_time"].isoformat(),
                "direction": skipped["direction"],
                "reason": skipped["reason"],
                "message": skipped.get("message"),
            }
            for skipped in backtest.skipped_signals
        ],
        "marketConditions": analysis["marketConditions"],
        "slTpOptimizer": analysis["slTpOptimizer"],
        "acsFactorRecommendation": analysis["acsFactorRecommendation"],
        "afterExitAnalysis": analysis["afterExitAnalysis"],
        "maeMfe": analysis["maeMfe"],
        "setupGrades": analysis["setupGrades"],
        "robustness": analysis["robustness"],
    }

    if job.get("_cancel"):
        return pooled_trade_inputs
    BACKTESTS[result_id] = result
    _save_backtest(result)
    if mark_job_complete:
        job.update(
            {
                "status": "completed",
                "progressPercent": 100,
                "currentStep": "Prototype simulation complete; results are unverified",
                "resultId": result_id,
            }
        )
    return pooled_trade_inputs


def _last_stored_candle_time(symbol: str) -> Optional[str]:
        candles = bar_store.load_m1(symbol)
        if candles.empty:
            return None
        time_column = "time" if "time" in candles.columns else "timestamp"
        if time_column not in candles.columns:
            return None
        stamps = pd.to_datetime(candles[time_column], utc=True, errors="coerce").dropna()
        return stamps.max().isoformat() if not stamps.empty else None


def _pooled_result(
        result_id: str,
        started_at: datetime,
        request: RunAllBacktestsRequest,
        successful_results: List[dict],
        pooled_inputs: List[dict],
        failures: List[dict],
) -> dict:
        precise_r = {
            (row["pair"], row["tradeId"]): row["rMultiple"]
            for row in pooled_inputs
        }
        namespaced_inputs = []
        for source in pooled_inputs:
            row = dict(source)
            original_trade_id = str(row["tradeId"])
            row["tradeId"] = f'{row["pair"]}:{original_trade_id}'
            hindsight = row.get("hindsight")
            if isinstance(hindsight, dict):
                row["hindsight"] = {
                    **hindsight,
                    "tradeId": row["tradeId"],
                }
            namespaced_inputs.append(row)

        analysis = analyse_pooled_inputs(
            namespaced_inputs,
            request.riskPerTradePercent,
            request.acsLookbackDays,
            request.afterExitCandles,
        )
        trades = [
            {
                **trade,
                "id": f'{trade.get("pair")}:{trade.get("id")}',
                "rMultiple": precise_r.get(
                    (trade.get("pair"), trade.get("id")),
                    trade.get("rMultiple", 0.0),
                ),
            }
            for result in successful_results
            for trade in result.get("trades", [])
        ]
        trades.sort(
            key=lambda trade: (
                pd.Timestamp(trade["openedAt"]),
                trade["pair"],
                trade["id"],
            )
        )

        equity_index = 100.0
        peak_index = equity_index
        equity_curve = []
        wins = losses = 0
        gains_r = losses_r = 0.0
        losing_streak = longest_losing_streak = 0
        for trade in trades:
            r_multiple = float(trade.get("rMultiple") or 0.0)
            if r_multiple > 0:
                wins += 1
                gains_r += r_multiple
                losing_streak = 0
            elif r_multiple < 0:
                losses += 1
                losses_r += abs(r_multiple)
                losing_streak += 1
                longest_losing_streak = max(longest_losing_streak, losing_streak)
            else:
                losing_streak = 0
            equity_index = max(
                0.0,
                equity_index * (1.0 + r_multiple * request.riskPerTradePercent / 100.0),
            )
            peak_index = max(peak_index, equity_index)
            equity_curve.append(
                {
                    "date": trade["openedAt"],
                    "equityIndex": round(equity_index, 6),
                    "drawdownPercent": round(
                        (peak_index - equity_index) / peak_index * 100.0
                        if peak_index > 0
                        else 100.0,
                        4,
                    ),
                }
            )

        if trades:
            total_r = sum(float(trade.get("rMultiple") or 0.0) for trade in trades)
            expectancy_r = total_r / len(trades)
            net_return_percent = (equity_index / 100.0 - 1.0) * 100.0
            max_drawdown_percent = max(
                (point["drawdownPercent"] for point in equity_curve),
                default=0.0,
            )
        else:
            total_r = expectancy_r = net_return_percent = max_drawdown_percent = 0.0

        instrument_rows = []
        for result in successful_results:
            symbol = result["config"]["pairs"][0]
            instrument_trades = sorted(
                [trade for trade in trades if trade["pair"] == symbol],
                key=lambda trade: pd.Timestamp(trade["openedAt"]),
            )
            r_values = [float(trade.get("rMultiple") or 0.0) for trade in instrument_trades]
            split_at = int(len(r_values) * 0.70)
            last_30 = r_values[split_at:]
            positive_r = sum(value for value in r_values if value > 0)
            negative_r = abs(sum(value for value in r_values if value < 0))
            instrument_rows.append(
                {
                    "instrument": symbol,
                    "trades": len(r_values),
                    "winRate": round(
                        sum(value > 0 for value in r_values) / len(r_values) * 100, 1
                    ) if r_values else 0.0,
                    "expectancyR": round(sum(r_values) / len(r_values), 3) if r_values else 0.0,
                    "profitFactorR": round(
                        min(positive_r / negative_r, 9.99) if negative_r else
                        (9.99 if positive_r else 0.0),
                        2,
                    ),
                    "maxDrawdownPercent": result["overview"]["maxDrawdownPercent"],
                    "last30NetR": round(sum(last_30), 3),
                    "last30Positive": sum(last_30) > 0,
                    "lastStoredCandleTime": result.get("batchData", {}).get("lastStoredCandleTime"),
                    "dataStartTime": result.get("dataQuality", {}).get("firstTime"),
                    "dataEndTime": result.get("dataQuality", {}).get("lastTime"),
                    "resultId": result["id"],
                }
            )

        positive_instruments = sum(row["last30Positive"] for row in instrument_rows if row["trades"])
        instruments_with_trades = sum(row["trades"] > 0 for row in instrument_rows)
        if instruments_with_trades == 0:
            pattern_sentence = "No successful instrument produced trades, so there is no cross-instrument pattern to compare."
        elif positive_instruments > instruments_with_trades / 2:
            pattern_sentence = (
                f"The last 30% was positive in {positive_instruments} of "
                f"{instruments_with_trades} instruments, so the positive pattern was present across most instruments."
            )
        elif positive_instruments:
            pattern_sentence = (
                f"The last 30% was positive in only {positive_instruments} of "
                f"{instruments_with_trades} instruments, so results were positive in a few rather than broadly."
            )
        else:
            pattern_sentence = (
                f"The last 30% was not positive in any of the {instruments_with_trades} "
                "instruments with trades."
            )

        data_dates = {
            row["instrument"]: row["lastStoredCandleTime"]
            for row in instrument_rows
        }
        data_dates.update(
            {
                failure["instrument"]: failure.get("lastStoredCandleTime")
                for failure in failures
            }
        )
        data_starts = [
            result.get("dataQuality", {}).get("firstTime")
            for result in successful_results
            if result.get("dataQuality", {}).get("firstTime")
        ]
        data_ends = [
            result.get("dataQuality", {}).get("lastTime")
            for result in successful_results
            if result.get("dataQuality", {}).get("lastTime")
        ]
        config = dict(successful_results[0]["config"]) if successful_results else {
            "strategyId": request.strategyId,
            "timeframe": request.timeframe.upper(),
            "historyLength": request.historyLength,
            "startingBalance": request.startingBalance,
            "currency": "USD",
            "riskPerTradePercent": request.riskPerTradePercent,
            "exitMode": request.exitMode,
            "acsLookbackDays": request.acsLookbackDays,
            "afterExitCandles": request.afterExitCandles,
            "parameters": {},
            "costs": request.costs.dict(),
        }
        config.update(
            {
                "id": result_id,
                "name": "Pooled",
                "pairs": list(TWO_GS_STRATEGIES.get(request.strategyId, BACKTEST_INSTRUMENTS)),
                "instrumentName": "Pooled instruments",
                "useStoredData": request.useStoredData,
            }
        )
        assumptions = [
            "Pooled analytics use only R, win rate, profit factor in R, ACS factors, and risk percent; dollar results are not added across instruments.",
            POOLED_CURVE_APPROXIMATION,
            "Pooled trades are ordered by entry time and treated sequentially for the normalized curve; overlapping instrument positions are not simulated concurrently.",
            "No candles are included in this result or its exports.",
            (
                "Stored-candle mode skipped the cTrader history refresh and used the candles already stored on this computer. Previously received broker specifications may be used. Any required historical currency conversion candles are still required."
                if request.useStoredData
                else "cTrader history was refreshed incrementally before each instrument run."
            ),
        ]
        assumptions.extend(
            f"{result['config']['pairs'][0]}: {warning}"
            for result in successful_results
            for warning in result.get("assumptions", [])
        )
        assumptions.extend(
            f"{failure['instrument']} was skipped: {failure['reason']}"
            for failure in failures
        )
        return {
            "kind": "pooled",
            "id": result_id,
            "name": "Pooled · " + (successful_results[0]["name"] if successful_results else request.strategyId),
            "strategyName": successful_results[0]["strategyName"] if successful_results else request.strategyId,
            "createdAt": started_at.isoformat(),
            "prototypeStatus": "unverified",
            "assumptions": assumptions,
            "config": config,
            "batchData": {
                "useStoredData": request.useStoredData,
                "instrumentRows": instrument_rows,
                "instrumentSettings": [
                    {
                        "instrument": result["config"]["pairs"][0],
                        "resultId": result["id"],
                        "config": result["config"],
                        "warnings": result.get("assumptions", []),
                    }
                    for result in successful_results
                ],
                "failures": failures,
                "dataStartTime": min(data_starts) if data_starts else None,
                "dataEndTime": max(data_ends) if data_ends else None,
                "patternConsistencySentence": pattern_sentence,
                "confidenceNote": analysis["acsFactorRecommendation"]["confidenceNote"],
                "pooledCurveMethod": POOLED_CURVE_APPROXIMATION,
            },
            "overview": {
                "totalTrades": len(trades),
                "wins": wins,
                "losses": losses,
                "winRate": round(wins / len(trades) * 100, 1) if trades else 0.0,
                "expectancyR": round(expectancy_r, 3),
                "profitFactorR": round(
                    min(gains_r / losses_r, 9.99) if losses_r else (9.99 if gains_r else 0.0),
                    2,
                ),
                "netReturnPercent": round(net_return_percent, 3),
                "maxDrawdownPercent": round(max_drawdown_percent, 3),
                "longestLosingStreak": longest_losing_streak,
                "equityCurve": equity_curve,
                "startingEquityIndex": 100.0,
                "finalEquityIndex": round(equity_index, 6),
            },
            "marketConditions": analysis["marketConditions"],
            "slTpOptimizer": analysis["slTpOptimizer"],
            "acsFactorRecommendation": analysis["acsFactorRecommendation"],
            "afterExitAnalysis": analysis["afterExitAnalysis"],
            "maeMfe": analysis["maeMfe"],
            "setupGrades": analysis["setupGrades"],
            "robustness": analysis["robustness"],
            "trades": trades,
            "instrumentDataDates": data_dates,
        }


def _run_all_backtests_job(job, result_id, started_at, req, changed):
        successful_results = []
        pooled_inputs = []
        failures = []
        instruments = TWO_GS_STRATEGIES.get(req.strategyId, BACKTEST_INSTRUMENTS)
        scale = 100.0 / len(instruments)

        for index, symbol in enumerate(instruments):
            if job.get("_cancel"):
                break
            prefix = f"Instrument {index + 1} of {len(instruments)}: {symbol}"
            job["progressPercent"] = int(index * scale)
            job["currentStep"] = (
                f"{prefix}: using stored candles"
                if req.useStoredData
                else f"{prefix}: refreshing cTrader history"
            )
            last_stored = None
            try:
                last_stored = _last_stored_candle_time(symbol)
                if req.strategyId == "validation_trivial" and symbol != "EURUSD":
                    raise RuntimeError(
                        "validation_trivial is a EURUSD-only simulator test strategy."
                    )
                symbol_req = req.model_copy(
                    deep=True,
                    update={"pairs": [symbol], "name": None},
                )
                if req.strategyId == "validation_trivial":
                    strategy = ValidationTrivial()
                else:
                    strategy = build_strategy(
                        req.strategyId, req.timeframe, req.variant, symbol
                    )
                    if changed:
                        strategy.parameters = dict(changed)
                run_name = f"{_run_name(symbol_req, strategy, changed)} · {symbol}"
                df, data_quality = _load_backtest_candles(
                    symbol_req,
                    symbol,
                    job,
                    refresh_history=not req.useStoredData,
                    progress_prefix=prefix,
                )
                last_stored = _last_stored_candle_time(symbol) or last_stored
                if job.get("_cancel"):
                    raise BacktestCancelled()
                config, max_exposure_note = _simulator_config(symbol_req, symbol)
                child_id = f"bt-run-{uuid.uuid4()}"
                inputs = _simulate_and_store(
                    job,
                    child_id,
                    started_at,
                    symbol_req,
                    strategy,
                    df,
                    data_quality,
                    run_name,
                    changed,
                    config,
                    max_exposure_note,
                    include_pool_inputs=True,
                    mark_job_complete=False,
                    progress_offset=index * scale,
                    progress_scale=scale,
                    progress_prefix=prefix,
                )
                if job.get("_cancel"):
                    break
                saved = BACKTESTS.get(child_id)
                if saved is None:
                    raise RuntimeError("The instrument simulation did not save its result.")
                saved["batchData"] = {
                    "useStoredData": req.useStoredData,
                    "lastStoredCandleTime": last_stored,
                }
                saved["config"]["useStoredData"] = req.useStoredData
                saved["assumptions"].append(
                    (
                        f"Stored candle mode: no cTrader history refresh was done; the latest locally stored M1 candle was {last_stored or 'not available'}."
                        if req.useStoredData
                        else f"Latest locally stored M1 candle after refresh: {last_stored or 'not available'}."
                    )
                )
                successful_results.append(saved)
                pooled_inputs.extend(inputs or [])
            except BacktestCancelled:
                break
            except Exception as error:
                failures.append(
                    {
                        "instrument": symbol,
                        "reason": f"{type(error).__name__}: {error}",
                        "lastStoredCandleTime": last_stored,
                    }
                )

        if job.get("_cancel"):
            return
        if not successful_results:
            job.update(
                {
                    "status": "failed",
                    "progressPercent": 100,
                    "currentStep": "All instrument runs failed: " + "; ".join(
                        f"{failure['instrument']}: {failure['reason']}" for failure in failures
                    )[:800],
                }
            )
            return
        pooled = _pooled_result(
            result_id,
            started_at,
            req,
            successful_results,
            pooled_inputs,
            failures,
        )
        BACKTESTS[result_id] = pooled
        _save_backtest(pooled)
        job.update(
            {
                "status": "completed",
                "progressPercent": 100,
                "currentStep": (
                    f"Completed {len(successful_results)} of {len(instruments)} "
                    "instrument runs; pooled result is unverified"
                ),
                "resultId": result_id,
            }
        )


@app.post("/api/backtests/run-all")
def start_all_backtests(req: RunAllBacktestsRequest):
    if req.strategyId != "validation_trivial" and req.strategyId not in STRATEGY_MODULES:
        raise HTTPException(status_code=400, detail=f"Unknown strategy: {req.strategyId}.")
    if req.currency.upper() != "USD":
        raise HTTPException(status_code=400, detail="This prototype reports account values in USD.")
    if req.costs.swapPerNight != 0:
        raise HTTPException(
            status_code=400,
            detail="Overnight swap is not modeled; set swapPerNight to 0.",
        )
    if req.dataPart not in DATA_PARTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unknown data part '{req.dataPart}'. Choose one of: {', '.join(DATA_PARTS)}.",
        )
    try:
        changed = clean_parameters(req.strategyId, req.parameters)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    years = {"1y": 1, "2y": 2, "5y": 5, "10y": 10}
    if req.historyLength != "Max available" and req.historyLength not in years:
        raise HTTPException(status_code=400, detail="Unsupported history length.")

    job_id = str(uuid.uuid4())
    result_id = f"bt-pooled-{uuid.uuid4()}"
    started_at = datetime.now(timezone.utc)
    job = {
        "jobId": job_id,
        "status": "running",
        "progressPercent": 0,
        "currentStep": "Starting sequential run for 8 instruments",
        "startedAt": started_at.isoformat(),
    }
    JOBS[job_id] = job
    threading.Thread(
        target=_run_all_backtests_job,
        args=(job, result_id, started_at, req, changed),
        daemon=True,
    ).start()
    return _public_job(job)


@app.get("/api/backtests/jobs/{job_id}")
def get_job_status(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        return {"status": "error"}
    return _public_job(job)

@app.post("/api/backtests/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    job = JOBS.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail=f"Backtest job {job_id} not found.")
    if job["status"] in ("queued", "running"):
        job["_cancel"] = True
        job["status"] = "cancelled"
        job["currentStep"] = "Cancelled by user"
    return _public_job(job)


@app.get("/api/backtests/symbol-check")
def get_backtest_symbol_check():
    """Return read-only cTrader symbol facts and wait briefly for DAX details."""
    instruments = []
    for symbol in SYMBOL_CHECK_INSTRUMENTS:
        manager = live_feed_hub.get(symbol)
        if symbol == "DAX":
            manager.wait_for_symbol_info(DAX_SPEC_WAIT_SECONDS)
        snapshot = manager.get_snapshot()
        diagnostic_object = manager.get_symbol_diagnostic()
        if diagnostic_object is None:
            diagnostic = {
                "canonical_symbol": symbol,
                "broker_symbol_name": None,
                "symbol_id": None,
                "lot_size": None,
                "min_volume": None,
                "step_volume": None,
                "max_volume": None,
                "pip_position": None,
                "base_asset_id": None,
                "quote_asset_id": None,
                "quote_currency": None,
                "missing_fields": [
                    "cTrader symbol details have not been received",
                    "lotSize",
                    "minVolume",
                    "stepVolume",
                    "maxVolume",
                    "pipPosition",
                    "baseAssetId",
                    "quoteAssetId",
                    "quote currency name (the feed only receives quoteAssetId)",
                ],
                "observed_at": None,
            }
        else:
            diagnostic = asdict(diagnostic_object)
        missing_fields = list(diagnostic["missing_fields"])
        if not diagnostic.get("quote_currency"):
            quote_note = (
                "Not provided as text; cTrader supplied quoteAssetId "
                f"{diagnostic.get('quote_asset_id')!s}."
            )
        else:
            quote_note = diagnostic["quote_currency"]
        row = {
            "instrument": symbol,
            "brokerSymbolName": diagnostic.get("broker_symbol_name"),
            "matchedAlias": (
                diagnostic.get("broker_symbol_name")
                if symbol == "DAX"
                else None
            ),
            "daxAliasCandidates": (
                list(DAX_SYMBOL_ALIASES_CHECKED) if symbol == "DAX" else []
            ),
            "symbolId": diagnostic.get("symbol_id"),
            "lotSize": diagnostic.get("lot_size"),
            "minVolume": diagnostic.get("min_volume"),
            "stepVolume": diagnostic.get("step_volume"),
            "maxVolume": diagnostic.get("max_volume"),
            "volumeUnitsFromCents": {
                "lotSize": (
                    diagnostic["lot_size"] / 100
                    if isinstance(diagnostic.get("lot_size"), int)
                    and not isinstance(diagnostic["lot_size"], bool)
                    else None
                ),
                "minVolume": (
                    diagnostic["min_volume"] / 100
                    if isinstance(diagnostic.get("min_volume"), int)
                    and not isinstance(diagnostic["min_volume"], bool)
                    else None
                ),
                "stepVolume": (
                    diagnostic["step_volume"] / 100
                    if isinstance(diagnostic.get("step_volume"), int)
                    and not isinstance(diagnostic["step_volume"], bool)
                    else None
                ),
                "maxVolume": (
                    diagnostic["max_volume"] / 100
                    if isinstance(diagnostic.get("max_volume"), int)
                    and not isinstance(diagnostic["max_volume"], bool)
                    else None
                ),
            },
            "pipPosition": diagnostic.get("pip_position"),
            "quoteCurrency": diagnostic.get("quote_currency"),
            "quoteCurrencyNote": quote_note,
            "baseAssetId": diagnostic.get("base_asset_id"),
            "quoteAssetId": diagnostic.get("quote_asset_id"),
            "missingFields": missing_fields,
            "connectionState": snapshot.get("connectionState"),
            "connectionMessage": snapshot.get("message"),
            "observedAt": diagnostic.get("observed_at"),
        }
        instruments.append(row)

    return {
        "readOnly": True,
        "checkedAt": datetime.now(timezone.utc).isoformat(),
        "note": "This check reads live cTrader symbol IDs and raw volumes; displayed volume units are raw values divided by 100. Backtests compare currencies with live EURUSD IDs and skip mismatches. It never places orders or changes backtest settings.",
        "instruments": instruments,
    }


def _compact_backtest_chart(result: dict) -> dict:
    overview = result.get("overview") or {}
    points = overview.get("equityCurve") or []
    point_limit = 1000
    if len(points) <= point_limit:
        return result

    equity_key = "equityIndex" if result.get("kind") == "pooled" else "equity"
    chart_keys = (equity_key, "drawdownPercent")
    bucket_count = (point_limit - 2) // (2 * len(chart_keys))
    bucket_size = ceil((len(points) - 2) / bucket_count)
    sampled = [points[0]]
    for start in range(1, len(points) - 1, bucket_size):
        bucket = range(start, min(start + bucket_size, len(points) - 1))
        extrema = set()
        for key in chart_keys:
            values = [points[index].get(key) or 0 for index in bucket]
            extrema.add(start + values.index(min(values)))
            extrema.add(start + values.index(max(values)))
        sampled.extend(points[index] for index in sorted(extrema))
    sampled.append(points[-1])
    return {**result, "overview": {**overview, "equityCurve": sampled}}


@app.get("/api/backtests/{backtest_id}")
def get_backtest_result(backtest_id: str, compactChart: bool = False):
    result = _get_backtest(backtest_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Backtest {backtest_id} not found.")
    return _compact_backtest_chart(result) if compactChart else result


@app.get("/api/backtests/{backtest_id}/exit-review")
def get_backtest_exit_review(
    backtest_id: str, windowMinutes: int = 60, tradeId: Optional[str] = None,
):
    if windowMinutes not in (60, 120):
        raise HTTPException(status_code=422, detail="Choose a 60- or 120-minute window.")
    result = _get_backtest(backtest_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Backtest {backtest_id} not found.")
    trades = result.get("trades", [])
    if tradeId is not None:
        trades = [trade for trade in trades if trade.get("id") == tradeId]
        if not trades:
            raise HTTPException(status_code=404, detail=f"Trade {tradeId} was not found.")

    config = result.get("config") or {}
    pooled = result.get("kind") == "pooled"
    per_instrument = {
        row["instrument"]: row["config"]
        for row in (result.get("batchData") or {}).get("instrumentSettings", [])
    }
    grouped = {}
    for trade in trades:
        reason = trade.get("exitReason") or trade.get("notes") or ""
        if not (reason.startswith(("stop_loss", "take_profit")) or reason == "runner"):
            continue
        symbol = trade.get("pair")
        if symbol:
            grouped.setdefault(symbol, []).append(trade)

    points, groups = [], []
    for symbol, instrument_trades in sorted(grouped.items()):
        settings = per_instrument.get(symbol, {}) if pooled else config
        duration = TIMEFRAME_LENGTHS.get(str(settings.get("timeframe") or config.get("timeframe", "")).upper())
        if duration is None:
            raise HTTPException(status_code=422, detail="The saved replay timeframe is unavailable.")
        pip_size = (settings.get("executionSpec") or {}).get("pipSize")
        spread_pips = (settings.get("costs") or {}).get("spreadPips")
        half_spread = None
        if spread_pips == 0:
            half_spread = 0.0
        elif spread_pips is not None and pip_size is not None and pip_size > 0:
            half_spread = spread_pips * pip_size / 2

        columns = ["time", "open", "high", "low"]
        minute_candles = pd.DataFrame(columns=columns)
        if half_spread is not None:
            starts = pd.to_datetime(
                [trade.get("openedAt") for trade in instrument_trades], utc=True, errors="coerce",
            ).dropna()
            ends = pd.to_datetime(
                [trade.get("closedAt") for trade in instrument_trades], utc=True, errors="coerce",
            ).dropna()
            path = bar_store.store_path(symbol)
            if len(starts) and len(ends) and path.is_file():
                try:
                    minute_candles = pd.read_parquet(path, columns=columns, filters=[
                        ("time", ">=", starts.min().to_pydatetime()),
                        ("time", "<", (ends.max() + pd.Timedelta(minutes=windowMinutes)).to_pydatetime()),
                    ]).sort_values("time").drop_duplicates("time")
                except FileNotFoundError:
                    # The rolling store can be replaced while a saved report is open.
                    pass
        instrument_points = analyse_exit_review(
            instrument_trades, minute_candles, half_spread, int(duration.total_seconds()), windowMinutes,
        )
        points.extend(instrument_points)
        groups.append({
            "pair": symbol,
            "strategyName": result.get("strategyName") or config.get("strategyId"),
            **summarize_exit_review(instrument_points),
        })

    trade_order = {trade["id"]: index for index, trade in enumerate(trades)}
    points.sort(key=lambda point: trade_order[point["tradeId"]])
    return {
        "windowMinutes": windowMinutes,
        "groups": groups,
        "trades": points,
        "otherExits": len(trades) - len(points),
    }


def build_full_backtest_export(
    result: dict, exported_at: Optional[datetime] = None
) -> dict:
    """Create the complete, candle-free JSON export without changing a saved run."""
    export_time = exported_at or datetime.now(timezone.utc)
    payload = dict(result)
    if result.get("kind") == "pooled":
        trades_by_id = {}
        for trade in result.get("trades", []):
            trade_id = trade.get("id")
            if not isinstance(trade_id, str) or not trade_id:
                raise ValueError(
                    "Pooled export integrity check failed: every trade must have a non-empty ID."
                )
            if trade_id in trades_by_id:
                raise ValueError(
                    f"Pooled export integrity check failed: duplicate trade ID '{trade_id}'."
                )
            if not isinstance(trade.get("pair"), str) or not trade["pair"]:
                raise ValueError(
                    f"Pooled export integrity check failed: trade '{trade_id}' has no instrument."
                )
            trades_by_id[trade_id] = trade

        seen_after_exit_ids = set()
        for item in result.get("afterExitAnalysis", []):
            if not isinstance(item, dict):
                raise ValueError(
                    "Pooled export integrity check failed: an after-exit record is not an object."
                )
            trade_id = item.get("tradeId")
            if not isinstance(trade_id, str) or not trade_id:
                raise ValueError(
                    "Pooled export integrity check failed: an after-exit record has no trade ID."
                )
            trade = trades_by_id.get(trade_id)
            if trade is None:
                raise ValueError(
                    f"Pooled export integrity check failed: after-exit record for '{trade_id}' has no matching trade."
                )
            if trade_id in seen_after_exit_ids:
                raise ValueError(
                    f"Pooled export integrity check failed: duplicate after-exit record for '{trade_id}'."
                )
            seen_after_exit_ids.add(trade_id)
            record_instruments = [
                value
                for value in (item.get("instrument"), item.get("pair"))
                if value is not None
            ]
            if not record_instruments:
                raise ValueError(
                    f"Pooled export integrity check failed: after-exit record for '{trade_id}' has no instrument."
                )
            for record_instrument in record_instruments:
                if (
                    record_instrument is not None
                    and record_instrument != trade.get("pair")
                ):
                    raise ValueError(
                        f"Pooled export integrity check failed: after-exit instrument for '{trade_id}' "
                        f"is '{record_instrument}', but its trade instrument is '{trade.get('pair')}'."
                    )
            if not isinstance(item.get("exitReason"), str) or not item["exitReason"]:
                raise ValueError(
                    f"Pooled export integrity check failed: after-exit record for '{trade_id}' has no exit reason."
                )
            if item["exitReason"] != trade.get("exitReason"):
                raise ValueError(
                    f"Pooled export integrity check failed: after-exit reason for '{trade_id}' "
                    f"is '{item['exitReason']}', but its trade exit reason is '{trade.get('exitReason')}'."
                )

    after_exit = {
        item.get("tradeId"): item
        for item in result.get("afterExitAnalysis", [])
        if isinstance(item, dict)
    }
    full_trades = []
    for source in result.get("trades", []):
        trade = dict(source)
        trade.update(
            {
                "instrument": source.get("pair"),
                "entryTime": source.get("openedAt"),
                "stop": source.get("stopLoss"),
                "target": source.get("takeProfit"),
                "exitTime": source.get("closedAt"),
                "lots": source.get("sizeLots"),
                "profit": source.get("pnl"),
                "R": source.get("rMultiple"),
                "grade": source.get("setupGrade"),
                "whyStrategyFired": source.get("signalReason"),
                "sweepFoundBeforeEntry": None,
                "sweepStatus": "Not recorded in the saved result.",
                "MAE": source.get("maeR"),
                "MFE": source.get("mfeR"),
                "afterExitMeasurements": after_exit.get(source.get("id")),
            }
        )
        full_trades.append(trade)
    def complete_settings(config: dict) -> dict:
        strategy_id = config.get("strategyId", "")
        overrides = config.get("parameters", {})
        settings = [
            {
                **setting,
                "selectedValue": overrides.get(setting["key"], setting.get("default")),
            }
            for setting in settings_for(strategy_id)
        ]
        return {**config, "allStrategySettings": settings}

    data_quality = result.get("dataQuality") or {}
    full_run_settings = {
        "sharedSettings": complete_settings(result.get("config", {})),
        "dataStartTime": data_quality.get("firstTime"),
        "dataEndTime": data_quality.get("lastTime"),
    }
    if result.get("kind") == "pooled":
        full_run_settings["instrumentSettings"] = [
            {
                "instrument": row.get("instrument"),
                "runSettings": complete_settings(row.get("config", {})),
                "warnings": row.get("warnings", []),
            }
            for row in result.get("batchData", {}).get("instrumentSettings", [])
        ]
    export_metadata = {
        "appVersion": APP_VERSION,
        "exportedAt": export_time.isoformat(),
        "notice": "Prototype results - unverified; do not treat as proven performance.",
        "candlesIncluded": False,
        "candlesNote": "Candle data is not included in this export.",
        "sweepStatusNote": (
            "Sweep status is null/not recorded where it was not stored with the original backtest. "
            "It is not inferred from later chart data."
        ),
        "warnings": result.get("assumptions", []),
    }
    return {
        "exportMetadata": export_metadata,
        "fullRunSettings": full_run_settings,
        **{key: value for key, value in payload.items() if key != "exportMetadata" and key != "trades"},
        "trades": full_trades,
    }


@app.get("/api/backtests/{backtest_id}/export/full")
def get_full_backtest_export(backtest_id: str):
    result = _get_backtest(backtest_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Backtest {backtest_id} not found.")
    return jsonable_encoder(build_full_backtest_export(result))


@app.get("/api/backtests/{backtest_id}/trades/{trade_id}/candles")
def get_backtest_trade_candles(backtest_id: str, trade_id: str):
    result = _get_backtest(backtest_id)
    if result is None:
        raise HTTPException(status_code=404, detail=f"Backtest {backtest_id} not found.")

    trade = next(
        (item for item in result.get("trades", []) if item.get("id") == trade_id),
        None,
    )
    if trade is None:
        raise HTTPException(
            status_code=404,
            detail=f"Trade {trade_id} was not found in backtest {backtest_id}.",
        )

    symbol = trade.get("pair")
    if not isinstance(symbol, str) or not symbol.strip():
        raise HTTPException(status_code=422, detail="This trade has no valid instrument name.")

    timeframe = str(result.get("config", {}).get("timeframe", "")).upper()
    if timeframe not in TIMEFRAME_LENGTHS or timeframe not in synthesizer.TIMEFRAMES:
        raise HTTPException(
            status_code=422,
            detail=f"Candles are not available for the saved timeframe '{timeframe}'.",
        )

    entry_time = pd.to_datetime(trade.get("openedAt"), utc=True, errors="coerce")
    exit_time = pd.to_datetime(trade.get("closedAt"), utc=True, errors="coerce")
    if pd.isna(entry_time) or pd.isna(exit_time):
        raise HTTPException(status_code=422, detail="This trade is missing a valid entry or exit time.")

    candle_length = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe])
    chart_start = entry_time - candle_length * 40
    window_end = exit_time + candle_length * 20
    result_config = result.get("config", {})
    strategy_id = trade.get("strategyId") or result_config.get("strategyId")
    inspector_details = {
        "keyLevels": [],
        "asiaRange": None,
        "missingLevels": [],
        "sweepMarkers": [],
        "sweepNote": None,
    }
    data_start = chart_start
    signal_time = pd.to_datetime(trade.get("signalTime"), utc=True, errors="coerce")
    if strategy_id == "asia_fade":
        if pd.isna(signal_time):
            inspector_details["missingLevels"] = list(ASIA_FADE_LEVEL_LABELS)
        else:
            previous_utc_day_start = signal_time.normalize() - pd.Timedelta(days=1)
            data_start = min(chart_start, previous_utc_day_start)
    padding = max(candle_length * 2, pd.Timedelta(hours=2))
    store_path = bar_store.store_path(symbol)
    if not store_path.is_file():
        raise HTTPException(
            status_code=404,
            detail=f"No stored 1-minute candle data is available for {symbol}.",
        )

    minute_candles = pd.read_parquet(
        store_path,
        columns=bar_store.COLUMNS,
        filters=[
            ("time", ">=", (data_start - padding).to_pydatetime()),
            ("time", "<=", (window_end + padding).to_pydatetime()),
        ],
    )
    if minute_candles.empty:
        raise HTTPException(
            status_code=404,
            detail=f"No stored 1-minute candles are available around this {symbol} trade.",
        )

    candles = synthesizer.build(minute_candles, timeframe)
    if strategy_id == "asia_fade" and not pd.isna(signal_time):
        completed_at_signal = candles.loc[
            candles["time"] + candle_length <= signal_time
        ].reset_index(drop=True)
        if completed_at_signal.empty:
            inspector_details["missingLevels"] = list(ASIA_FADE_LEVEL_LABELS)
        else:
            inspector_details, asia_session_start = _asia_fade_inspector_details(
                completed_at_signal,
                timeframe,
                signal_time.to_pydatetime(),
                symbol,
                str(trade.get("direction", "")),
                str(result_config.get("variant") or "sweep_reclaim"),
                result_config.get("parameters", {}),
            )
            chart_start = min(chart_start, asia_session_start)

    chart_candles = candles[
        (candles["time"] >= chart_start) & (candles["time"] <= window_end)
    ].reset_index(drop=True)
    if chart_candles.empty:
        raise HTTPException(
            status_code=404,
            detail=f"No {timeframe} candles are available around this {symbol} trade.",
        )

    return {
        "tradeId": trade_id,
        "pair": symbol,
        "timeframe": timeframe,
        **inspector_details,
        "candles": [
            {
                "time": candle["time"].isoformat(),
                "open": float(candle["open"]),
                "high": float(candle["high"]),
                "low": float(candle["low"]),
                "close": float(candle["close"]),
                "volume": float(candle["volume"]),
            }
            for _, candle in chart_candles.iterrows()
        ],
    }


def _asia_fade_inspector_details(
    candles: pd.DataFrame,
    timeframe: str,
    signal_time: datetime,
    symbol: str,
    direction: str,
    variant: str,
    parameters: Dict[str, Any],
):
    facts = build_market_facts(
        candles,
        timeframe,
        signal_time,
        get_instrument_spec(symbol),
    )
    level_definitions = (
        (
            "asia_high",
            "Asia high",
            "Asia H",
            facts.asia.high,
            "Highest high recorded during the Asia session used by Asia Fade.",
        ),
        (
            "asia_low",
            "Asia low",
            "Asia L",
            facts.asia.low,
            "Lowest low recorded during the Asia session used by Asia Fade.",
        ),
        (
            "previous_day_high",
            "Previous-day high",
            "PDH",
            facts.previous_day.high,
            "Highest observed price during the previous UTC day.",
        ),
        (
            "previous_day_low",
            "Previous-day low",
            "PDL",
            facts.previous_day.low,
            "Lowest observed price during the previous UTC day.",
        ),
        (
            "previous_day_equilibrium",
            "Previous-day equilibrium",
            "PD EQ",
            facts.previous_day.equilibrium,
            "The 50% midpoint of the previous UTC day's high and low.",
        ),
    )
    key_levels = []
    missing_levels = []
    for level_id, label, short_label, price, description in level_definitions:
        if price is None:
            missing_levels.append(label)
            continue
        key_levels.append(
            {
                "id": level_id,
                "label": label,
                "shortLabel": short_label,
                "price": float(price),
                "description": description,
            }
        )

    asia_range = (
        {"high": float(facts.asia.high), "low": float(facts.asia.low)}
        if facts.asia.high is not None and facts.asia.low is not None
        else None
    )
    session_date = facts.asia.session_date or signal_time.astimezone(SAST).date().isoformat()
    asia_session_start = datetime.combine(
        datetime.fromisoformat(session_date).date(),
        datetime_time(1, 0),
        tzinfo=SAST,
    ).astimezone(timezone.utc)

    sweep_markers = []
    sweep_note = None
    if facts.asia.high is None or facts.asia.low is None:
        pass
    elif facts.average_candle_size is None:
        sweep_note = "Sweep could not be checked because average candle size is unavailable."
    else:
        settings = parameters if isinstance(parameters, dict) else {}
        window_candles = int(settings.get("rejection_window_candles", 2))
        minimum_sweep_acs = float(settings.get("sweep_minimum_acs", 0.1))
        maximum_sweep_acs = float(settings.get("sweep_maximum_acs", 2.0))
        if variant == "second_candle_confirmation":
            sweep_window = candles.iloc[-window_candles - 1 : -1]
        else:
            sweep_window = candles.tail(window_candles)

        if direction == "BUY":
            boundary_id = "asia_low"
            boundary_label = "Asia low"
            boundary_price = float(facts.asia.low)
            sweep_direction = "bullish"
        else:
            boundary_id = "asia_high"
            boundary_label = "Asia high"
            boundary_price = float(facts.asia.high)
            sweep_direction = "bearish"

        for candle_index, candle in sweep_window.iterrows():
            single_candle = sweep_window.loc[[candle_index]]
            if close_back_rejection(
                single_candle,
                boundary_price,
                sweep_direction,
                facts.average_candle_size,
                minimum_sweep_acs=minimum_sweep_acs,
                maximum_sweep_acs=maximum_sweep_acs,
                window_candles=window_candles,
            ):
                candle_time = candle["time"].isoformat()
                sweep_markers.append(
                    {
                        "boundary": boundary_id,
                        "label": boundary_label,
                        "sweepTime": candle_time,
                        "sweepPrice": float(
                            candle["low"] if sweep_direction == "bullish" else candle["high"]
                        ),
                        "reclaimTime": (
                            candle["time"] + pd.Timedelta(TIMEFRAME_LENGTHS[timeframe])
                        ).isoformat(),
                        "reclaimPrice": float(candle["close"]),
                    }
                )
                break
        if not sweep_markers:
            sweep_note = "No sweep of the Asia high or low was found before this entry."

    return (
        {
            "keyLevels": key_levels,
            "asiaRange": asia_range,
            "missingLevels": missing_levels,
            "sweepMarkers": sweep_markers,
            "sweepNote": sweep_note,
        },
        pd.Timestamp(asia_session_start),
    )


@app.delete("/api/backtests/{backtest_id}")
def delete_backtest(backtest_id: str):
    if (
        backtest_id not in BACKTESTS
        and backtest_id not in SAVED_BACKTEST_SUMMARIES
    ):
        raise HTTPException(status_code=404, detail=f"Backtest {backtest_id} not found.")
    BACKTESTS.pop(backtest_id, None)
    SAVED_BACKTEST_SUMMARIES.pop(backtest_id, None)
    for suffix in ("", ".summary"):
        path = _saved_backtest_path(backtest_id, suffix)
        if path is not None and path.is_file():
            path.unlink()
    return {"deleted": True, "id": backtest_id}

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
