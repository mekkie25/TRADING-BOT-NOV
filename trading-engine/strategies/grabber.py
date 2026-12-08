"""Grabber and EQ variants, driven by an Asia-boundary sweep and EQ reaction."""

from typing import Dict, List, Optional

import pandas as pd

from broker.instrument_specs import InstrumentSpec, get_instrument_spec
from engine.models import Direction, Signal
from knowledge.operational_definitions import (
    chop_present,
    close_back_rejection,
    level_holds,
)
from strategies.base import BarContext
from strategies.common import make_signal
from strategies.context import MarketFacts, build_market_facts
from strategies.stop_presets import preset_stop, preset_unit


VARIANTS = ("standard", "reverse_kick", "eq_confirmation")


def evaluate(
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Optional[Dict[str, object]] = None,
    variant: str = "standard",
) -> Optional[Signal]:
    """Evaluate Grabber strategy trigger on completed candles.

    Supports three master-file variants:
    - 'standard': sweep Asia extreme, close back inside, EQ holds -> enter in sweep bounce direction
    - 'reverse_kick': sweep Asia extreme, close back inside, price at EQ -> enter counter to sweep bounce
    - 'eq_confirmation': confirmation entry waiting for candle closing away from EQ
    """
    if variant not in VARIANTS:
        raise ValueError(f"Unknown Grabber variant: {variant}.")

    settings = dict(parameters or {})
    preset = preset_stop(instrument_spec.symbol, settings.get("stop_preset", ""))
    if preset is not None:
        settings["fixed_stop"] = preset
        settings["fixed_stop_unit"] = preset_unit(
            settings.get("stop_preset", ""),
            "points" if instrument_spec.point_size else "pips",
        )
    min_candles = int(settings.get("minimum_candles", 3))
    if len(candles) < min_candles or facts.average_candle_size is None:
        return None

    # Session filter: London and New York by default, configurable
    allowed_sessions = settings.get("allowed_sessions", ("London", "New York"))
    if allowed_sessions is not None and facts.session.name not in allowed_sessions:
        return None

    asia_high = facts.asia.high
    asia_low = facts.asia.low
    if asia_high is None or asia_low is None:
        return None

    # EQ level: taken from facts.previous_day.equilibrium by default; Asia range EQ is an option
    eq_source = str(settings.get("eq_source", "previous_day")).lower()
    if eq_source == "asia":
        equilibrium = (asia_high + asia_low) / 2.0
    else:
        equilibrium = facts.previous_day.equilibrium

    if equilibrium is None:
        return None

    acs = facts.average_candle_size
    if acs <= 0:
        return None

    # Optional chop skip filter
    if bool(settings.get("skip_chop", False)):
        chop_count = int(settings.get("chop_candles", 5))
        if len(candles) >= chop_count and chop_present(candles, acs, candle_count=chop_count):
            return None

    window_candles = int(settings.get("rejection_window_candles", 3))
    min_sweep = float(settings.get("sweep_minimum_acs", 0.1))
    max_sweep = float(settings.get("sweep_maximum_acs", 2.0))

    # Detect sweep and close-back reclaim at Asia boundaries. Read BOTH sides on
    # their own. The old code read the bearish side only when the bullish check
    # failed, so a window where both Asia extremes were swept silently became a
    # one-sided BUY. Both sides are now explicit (the audit's top Grabber finding).
    bullish_sweep = close_back_rejection(
        candles.tail(window_candles),
        asia_low,
        "bullish",
        acs,
        minimum_sweep_acs=min_sweep,
        maximum_sweep_acs=max_sweep,
        window_candles=window_candles,
    )
    bearish_sweep = close_back_rejection(
        candles.tail(window_candles),
        asia_high,
        "bearish",
        acs,
        minimum_sweep_acs=min_sweep,
        maximum_sweep_acs=max_sweep,
        window_candles=window_candles,
    )
    if bullish_sweep and bearish_sweep:
        # Both Asia extremes were swept and reclaimed. That is a two-sided
        # liquidity sweep, not a one-sided Grabber. Skip by default; the
        # caller may ask for an explicit EQ-side decision instead.
        both_policy = str(settings.get("both_swept_policy", "skip")).lower()
        if both_policy != "equilibrium":
            return None
        direction = Direction.BUY if float(candles.iloc[-1]["close"]) >= equilibrium else Direction.SELL
    elif bullish_sweep:
        direction = Direction.BUY
    elif bearish_sweep:
        direction = Direction.SELL
    else:
        return None

    current = candles.iloc[-1]
    previous = candles.iloc[-2]
    current_close = float(current["close"])
    current_low = float(current["low"])
    current_high = float(current["high"])
    prev_low = float(previous["low"])
    prev_high = float(previous["high"])

    # Kill rule: candle closing back outside the swept extreme
    if direction == Direction.BUY and current_close <= asia_low:
        return None
    if direction == Direction.SELL and current_close >= asia_high:
        return None

    touch_tol = float(settings.get("touch_distance_acs", 0.25)) * acs
    wick_tol = float(settings.get("hold_wick_tolerance_acs", 0.25))
    hold_count = int(settings.get("hold_candles", 1))

    entry_model = str(settings.get("entry_model", "classic")).lower()
    if entry_model == "dossier":
        # Mentor dossier: enter after the reclaim candle on an EQ rejection OR a
        # 5-minute close through EQ in the trade direction. No generic
        # continuation close (the old eq_confirmation variant did that).
        if direction == Direction.BUY:
            eq_rejection = current_low <= equilibrium + touch_tol and current_close > equilibrium
        else:
            eq_rejection = current_high >= equilibrium - touch_tol and current_close < equilibrium
        eq_break_close = (
            current_close > equilibrium if direction == Direction.BUY else current_close < equilibrium
        )
        confirmed = bool(eq_rejection or eq_break_close)
    elif variant == "standard":
        if direction == Direction.BUY:
            confirmed = (
                current_close > equilibrium
                and (prev_low <= equilibrium + touch_tol or current_low <= equilibrium + touch_tol)
                and level_holds(
                    candles.tail(hold_count + 1),
                    equilibrium,
                    "bullish",
                    acs,
                    hold_candles=hold_count,
                    wick_tolerance_acs=wick_tol,
                )
            )
        else:
            confirmed = (
                current_close < equilibrium
                and (prev_high >= equilibrium - touch_tol or current_high >= equilibrium - touch_tol)
                and level_holds(
                    candles.tail(hold_count + 1),
                    equilibrium,
                    "bearish",
                    acs,
                    hold_candles=hold_count,
                    wick_tolerance_acs=wick_tol,
                )
            )
    elif variant == "reverse_kick":
        direction = Direction.SELL if direction == Direction.BUY else Direction.BUY
        # Price rallied/dropped toward EQ and is on the reverse side of EQ
        if direction == Direction.SELL:
            eq_tested = (prev_high >= equilibrium - touch_tol or current_high >= equilibrium - touch_tol)
            confirmed = eq_tested and (current_close < equilibrium)
        else:
            eq_tested = (prev_low <= equilibrium + touch_tol or current_low <= equilibrium + touch_tol)
            confirmed = eq_tested and (current_close > equilibrium)
    else:
        # eq_confirmation: waiting for confirming candle closing away from previous close
        confirmed = (
            current_close > float(previous["close"])
            if direction == Direction.BUY
            else current_close < float(previous["close"])
        )

    if not confirmed:
        return None

    sweep_extreme = (
        float(candles.tail(window_candles)["low"].min())
        if direction == Direction.BUY
        else float(candles.tail(window_candles)["high"].max())
    )

    if entry_model == "dossier":
        # Dossier entry model: the stop/target ladder is the dossier default.
        # Default stop is a fixed 30 pips. The dossier_stop setting selects the
        # dossier stop mode: "fixed" (default) or "structural". When
        # dossier_stop is "fixed", fixed_stop / stop_preset really apply here.
        # Target ladder in dossier order: Asia opposite extreme, then the daily
        # pivot, then EQ. The dossier_target setting selects how that ladder is
        # used: "ladder_order" (default) or "nearest".
        daily_pivot = facts.previous_day.pivots.get("P")
        ladder_mode = str(settings.get("dossier_target", "ladder_order")).lower()
        if direction == Direction.BUY:
            rungs = [asia_high, daily_pivot, equilibrium]
            ahead = [r for r in rungs if r is not None and r > current_close]
            fallback = current_close + 2.0 * (current_close - sweep_extreme)
        else:
            rungs = [asia_low, daily_pivot, equilibrium]
            ahead = [r for r in rungs if r is not None and r < current_close]
            fallback = current_close - 2.0 * (sweep_extreme - current_close)
        if not ahead:
            target = fallback
        elif ladder_mode == "nearest":
            target = min(ahead) if direction == Direction.BUY else max(ahead)
        else:
            target = ahead[0]  # dossier order: Asia extreme, daily pivot, EQ
        dossier_settings = dict(settings)
        stop_choice = str(settings.get("dossier_stop", "fixed")).lower()
        dossier_settings.setdefault("sl_mode", "structural" if stop_choice == "structural" else "fixed")
        dossier_settings.setdefault("tp_mode", "structural")
        return make_signal(
            name="grabber",
            variant=variant,
            direction=direction,
            candles=candles,
            facts=facts,
            instrument_spec=instrument_spec,
            parameters=dossier_settings,
            structural_stop_price=sweep_extreme,
            structural_target_price=target,
            default_stop=float(settings.get("fixed_stop", 30.0)),
            default_target=float(settings.get("fixed_target", 60.0)),
            default_distance_unit=settings.get(
                "distance_unit",
                "points" if instrument_spec.point_size else "pips",
            ),
            extra_reasons=(),
        )

    # Target selection: default to Asia extreme, with previous daily high/low or pivots selectable
    target_choice = str(settings.get("target_choice", "asia_extreme")).lower()
    if direction == Direction.BUY:
        if target_choice in ("previous_day", "previous_day_extreme", "pdh", "previous_day_high"):
            target = facts.previous_day.high or asia_high
        elif target_choice == "pivot":
            target = facts.previous_day.pivots.get("R1") or asia_high
        else:  # default asia_extreme
            target = (
                asia_high
                if current_close < asia_high
                else (facts.previous_day.high or facts.previous_day.pivots.get("R1"))
            )
    else:
        if target_choice in ("previous_day", "previous_day_extreme", "pdl", "previous_day_low"):
            target = facts.previous_day.low or asia_low
        elif target_choice == "pivot":
            target = facts.previous_day.pivots.get("S1") or asia_low
        else:  # default asia_extreme
            target = (
                asia_low
                if current_close > asia_low
                else (facts.previous_day.low or facts.previous_day.pivots.get("S1"))
            )

    return make_signal(
        name="grabber",
        variant=variant,
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=settings,
        structural_stop_price=sweep_extreme,
        structural_target_price=target,
        default_stop=float(settings.get("fixed_stop", 30.0)),
        default_target=float(settings.get("fixed_target", 60.0)),
        default_distance_unit=settings.get(
            "distance_unit",
            "points" if instrument_spec.point_size else "pips",
        ),
    )


class GrabberStrategy:
    """Strategy class implementing the Strategy protocol for the simulator."""

    def __init__(
        self,
        timeframe: str = "M5",
        symbols: Optional[List[str]] = None,
        variant: str = "standard",
        parameters: Optional[Dict[str, object]] = None,
    ) -> None:
        self.name = "grabber"
        self.timeframe = timeframe.upper()
        self.symbols = symbols or ["US30", "NAS100", "EURUSD", "XAUUSD", "DAX"]
        self.variant = variant
        self.parameters = parameters or {}

    def on_bar(self, ctx: BarContext) -> Optional[Signal]:
        spec = get_instrument_spec(ctx.symbol)
        facts = build_market_facts(ctx.df, self.timeframe, ctx.current_time, spec)
        return evaluate(
            candles=ctx.df,
            facts=facts,
            instrument_spec=spec,
            parameters=self.parameters,
            variant=self.variant,
        )
