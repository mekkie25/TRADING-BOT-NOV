"""The list of strategies the backtester can run, and the shared adapter that runs them.

Most strategy files expose a plain `evaluate(...)` function. The simulator needs an
object with `name`, `timeframe`, `symbols` and `on_bar(ctx)`. `EvaluateStrategy` is
that object for ANY evaluate-style strategy, so no strategy file has to change.

The adapter does not alter any strategy's logic: it builds the market facts exactly
the way the existing strategy classes do (Grabber, Asia fade, ...) and hands the
candles, facts, instrument spec, parameters, variant and timeframe to `evaluate`.

`evaluate_with_facts` does the same hand-over with facts that were built earlier
(the saved market facts), so a backtest can skip rebuilding them on every candle.
"""

import importlib
import inspect
import math
import time

import pandas as pd
from typing import Callable, Dict, List, Optional

from broker.instrument_specs import get_instrument_spec
from engine.models import Signal
from strategies.base import BarContext
from data.timeframes import TIMEFRAME_LENGTHS
from strategies.context import build_market_facts

# strategy id -> module that holds its evaluate() function
STRATEGY_MODULES: Dict[str, str] = {
    "all_time_high": "strategies.all_time_high",
    "asia_breakout": "strategies.asia_breakout",
    "asia_fade": "strategies.asia_fade",
    "cracker": "strategies.cracker",
    "ema_200_pullback": "strategies.ema_200_pullback",
    "five_thirteen": "strategies.five_thirteen",
    "first_pullback": "strategies.first_pullback",
    "grabber": "strategies.grabber",
    "grids": "strategies.grids",
    "ifvg": "strategies.ifvg",
    "intra_range": "strategies.intra_range",
    "oes": "strategies.oes",
    "orb": "strategies.orb",
    "orb_value_reversal": "strategies.orb_value_reversal",
    "pdh_pdl_reversal": "strategies.pdh_pdl_reversal",
    "power_ranger": "strategies.power_ranger",
    "reversal": "strategies.reversal",
    "session_low_reversal": "strategies.session_low_reversal",
    "value_area": "strategies.value_area",
    "vwap": "strategies.vwap",
}

DEFAULT_TIMEFRAME = "M5"

# Each candle, a strategy is shown only the most recent candles instead of the whole history.
# The window is the longer of LOOKBACK_DAYS and MIN_LOOKBACK_BARS. The bar floor keeps the
# 200-period moving average fully settled (older candles carry about 2e-9 of its weight).
# Strategies listed in FULL_HISTORY_STRATEGIES genuinely need every candle so far.
LOOKBACK_DAYS = 7
MIN_LOOKBACK_BARS = 2000
FULL_HISTORY_STRATEGIES = {"all_time_high"}


def lookback_bars_for(strategy_id: str, timeframe: str) -> Optional[int]:
    """How many recent candles the strategy is shown; None means the full history."""
    if strategy_id in FULL_HISTORY_STRATEGIES:
        return None
    minutes = pd.Timedelta(TIMEFRAME_LENGTHS[timeframe.upper()]).total_seconds() / 60
    return max(MIN_LOOKBACK_BARS, math.ceil(LOOKBACK_DAYS * 1440 / minutes))


def _module(strategy_id: str):
    if strategy_id not in STRATEGY_MODULES:
        raise KeyError(f"Unknown strategy: {strategy_id}")
    return importlib.import_module(STRATEGY_MODULES[strategy_id])


def _evaluate_function(strategy_id: str) -> Callable[..., Optional[Signal]]:
    return _module(strategy_id).evaluate


def warm_all() -> Dict[str, float]:
    """Import every strategy module and read its variants, default and settings once.

    Importing all strategy modules costs a few seconds (each one pulls in pandas).
    Doing it while the API starts means the first screen load does not pay for it.
    Returns how long each part took, in seconds.
    """
    from strategies.parameters import settings_for

    started = time.perf_counter()
    for strategy_id in STRATEGY_MODULES:
        _module(strategy_id)
    imported = time.perf_counter()
    for strategy_id in STRATEGY_MODULES:
        variants_for(strategy_id)
        default_variant_for(strategy_id)
        settings_for(strategy_id)
    finished = time.perf_counter()
    return {
        "imports": round(imported - started, 2),
        "settings": round(finished - imported, 2),
        "total": round(finished - started, 2),
    }


def variants_for(strategy_id: str) -> List[str]:
    """The variant names the strategy accepts (empty when it has no variants)."""
    declared = getattr(_module(strategy_id), "VARIANTS", None)
    return list(declared) if declared else []


def default_variant_for(strategy_id: str) -> Optional[str]:
    """The variant the strategy uses when none is chosen (its evaluate() default)."""
    parameter = inspect.signature(_evaluate_function(strategy_id)).parameters.get("variant")
    if parameter is None or parameter.default is inspect.Parameter.empty:
        return None
    return parameter.default


class EvaluateStrategy:
    """Runs one evaluate()-style strategy inside the simulator."""

    def __init__(
        self,
        strategy_id: str,
        timeframe: str = DEFAULT_TIMEFRAME,
        variant: Optional[str] = None,
        symbols: Optional[List[str]] = None,
        parameters: Optional[Dict[str, object]] = None,
        lookback_bars: Optional[int] = -1,
        acs_lookback_days: int = 0,
    ) -> None:
        self._evaluate = _evaluate_function(strategy_id)
        self._accepted = set(inspect.signature(self._evaluate).parameters)

        allowed_variants = variants_for(strategy_id)
        if variant is not None and allowed_variants and variant not in allowed_variants:
            raise ValueError(
                f"Unknown variant '{variant}' for {strategy_id}. "
                f"Choose one of: {', '.join(allowed_variants)}."
            )

        self.name = strategy_id
        self.timeframe = timeframe.upper()
        self.symbols = symbols or ["EURUSD"]
        self.variant = variant or default_variant_for(strategy_id)
        self.parameters = parameters or {}
        if isinstance(acs_lookback_days, bool) or not isinstance(acs_lookback_days, int) or acs_lookback_days < 0:
            raise ValueError("acs_lookback_days must be a non-negative integer.")
        self.acs_lookback_days = acs_lookback_days
        # -1 means "use the default window for this strategy"; None means the full history.
        self.lookback_bars = (
            lookback_bars_for(strategy_id, self.timeframe) if lookback_bars == -1 else lookback_bars
        )

    def _run(self, candles: pd.DataFrame, facts, spec) -> Optional[Signal]:
        arguments = {
            "candles": candles,
            "facts": facts,
            "instrument_spec": spec,
            "parameters": self.parameters,
        }
        if "variant" in self._accepted and self.variant is not None:
            arguments["variant"] = self.variant
        if "timeframe" in self._accepted:
            arguments["timeframe"] = self.timeframe
        return self._evaluate(**arguments)

    def on_bar(self, ctx: BarContext) -> Optional[Signal]:
        spec = get_instrument_spec(ctx.symbol)
        candles = ctx.df if self.lookback_bars is None else ctx.df.tail(self.lookback_bars)
        facts = build_market_facts(
            candles,
            self.timeframe,
            ctx.current_time,
            spec,
            acs_lookback_days=self.acs_lookback_days,
            average_candle_size_override=ctx.average_candle_size,
            acs_candles=ctx.df,
            profile_window=str(self.parameters.get("volume_profile_window", "session")),
        )
        return self._run(candles, facts, spec)

    def evaluate_with_facts(self, candles: pd.DataFrame, facts, symbol: str) -> Optional[Signal]:
        """Same decision as on_bar, using market facts that were built and saved earlier.

        `candles` must be the same window on_bar would use (the most recent
        `lookback_bars` candles up to and including the current one).
        """
        return self._run(candles, facts, get_instrument_spec(symbol))


def build_strategy(
    strategy_id: str,
    timeframe: str = DEFAULT_TIMEFRAME,
    variant: Optional[str] = None,
    symbol: str = "EURUSD",
    acs_lookback_days: int = 0,
) -> EvaluateStrategy:
    return EvaluateStrategy(
        strategy_id,
        timeframe=timeframe,
        variant=variant,
        symbols=[symbol.upper()],
        acs_lookback_days=acs_lookback_days,
    )


def list_strategy_ids() -> List[str]:
    return list(STRATEGY_MODULES)
