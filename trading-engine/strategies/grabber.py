"""Grabber and EQ variants, driven by an Asia-boundary sweep and EQ reaction."""

from math import isfinite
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
from strategies.two_gs_asia import asia_signal, completed_sweeps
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

    partial_percentages = (
        float(settings.get("partial_1_percent", 50.0)),
        float(settings.get("partial_2_percent", 25.0)),
    )
    if any(not 0 <= value < 100 for value in partial_percentages) or sum(partial_percentages) >= 100:
        raise ValueError("Grabber partial percentages must leave some size for the runner.")
    be_rule = str(settings.get("be_rule", "none"))
    if be_rule not in ("none", "80pct_of_target", "at_1R", "close_beyond_pivot"):
        raise ValueError(f"Unsupported Grabber break-even rule: {be_rule}.")
    fallback_multiples = [
        float(settings.get("fallback_partial_r", 1.0)),
        float(settings.get("fallback_close_r", 2.0)),
        float(settings.get("fallback_runner_r", 3.0)),
    ]
    if not 0 < fallback_multiples[0] < fallback_multiples[1] < fallback_multiples[2] < float("inf"):
        raise ValueError("Grabber R targets must be positive, finite, and increasing.")

    if entry_model == "dossier":
        buying = direction == Direction.BUY
        pivots = facts.previous_day.pivots
        target_candidates = [
            price for price in (
                asia_high if buying else asia_low,
                pivots.get("P"),
                equilibrium,
                pivots.get("R1" if buying else "S1"),
                facts.previous_day.high if buying else facts.previous_day.low,
            ) if price is not None
        ]
        eq_retrace_exit = bool(settings.get("eq_retrace_exit", False))
        target_plan = Signal(
            direction=direction,
            target_candidates=target_candidates,
            fallback_target_r_multiples=fallback_multiples,
        )
        dossier_settings = dict(settings)
        stop_choice = str(settings.get("dossier_stop", "fixed")).lower()
        dossier_settings.setdefault("sl_mode", "structural" if stop_choice == "structural" else "fixed")
        dossier_settings.setdefault("tp_mode", "structural")
        targets = target_plan.targets_ahead_of(current_close, current_close)
        # The shared builder validates the target before returning the resolved stop.
        provisional_target = targets[0] if targets else current_close + (acs if buying else -acs)
        signal = make_signal(
            name="grabber",
            variant=variant,
            direction=direction,
            candles=candles,
            facts=facts,
            instrument_spec=instrument_spec,
            parameters=dossier_settings,
            structural_stop_price=sweep_extreme,
            structural_target_price=provisional_target,
            default_stop=float(settings.get("fixed_stop", 30.0)),
            default_target=float(settings.get("fixed_target", 60.0)),
            default_distance_unit=settings.get(
                "distance_unit",
                "points" if instrument_spec.point_size else "pips",
            ),
            extra_reasons=(),
        )
        if signal is not None:
            if signal.sl_mode == "structural":
                planned_stop = signal.structural_stop_price
            else:
                planned_stop = current_close - signal.stop_distance if buying else current_close + signal.stop_distance
            targets = target_plan.targets_ahead_of(current_close, planned_stop)
            signal.structural_target_price = targets[0] if targets else None
            signal.target_candidates = target_candidates
            signal.fallback_target_r_multiples = fallback_multiples
            signal.definition_parameters["eq_retrace_exit"] = eq_retrace_exit
            signal.partial_exit_percentages = partial_percentages
            signal.break_even_rule = be_rule
            signal.daily_pivot = pivots.get("P")
        return signal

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

    signal = make_signal(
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
    if signal is not None:
        signal.fallback_target_r_multiples = fallback_multiples
        signal.partial_exit_percentages = partial_percentages
        signal.break_even_rule = be_rule
        signal.daily_pivot = facts.previous_day.pivots.get("P")
    return signal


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


TWO_GS_VARIANTS = ("standard", "reverse_kick", "continuation", "a_tier")


def evaluate_2gs(bars, low, high, first_side, first_close, sides_taken, instrument, variant, parameters):
    settings = dict(parameters)
    if not bars or (settings.get("use_day_type_filter", True) and len(sides_taken) == 2):
        return None
    recent = list(bars)
    row = recent[-1]
    if not isfinite(row.acs) or row.acs <= 0:
        return None
    eq = (high + low) / 2 if settings.get("eq_reference", "previous_day") == "asia" else row.eq
    if not isfinite(eq):
        return None
    lookback = int(settings.get("max_reclaim_age_candles", 12))
    touch = float(settings.get("touch_distance_acs", 0.25)) * row.acs
    for index in range(len(recent) - 2, max(0, len(recent) - lookback - 1), -1):
        sweeps = completed_sweeps(recent[:index + 1], low, high, settings)
        if len(sweeps) != 1:
            continue
        sweep = sweeps[0]
        side = sweep.side
        boundary = low if side == 1 else high
        wick = "low" if side == 1 else "high"
        if not any(0 <= side * (getattr(candle, wick) - boundary) <= touch
                   for candle in recent[max(0, sweep.index - lookback):sweep.index]):
            continue
        after = recent[index + 1:]
        if any(side * (candle.close - boundary) < 0 for candle in after):
            return None
        previous = recent[-2]
        if variant == "reverse_kick":
            width = row.high - row.low
            rejection_wick = row.high - max(row.close, row.open) if side == 1 else min(row.close, row.open) - row.low
            valid = (
                width > 0 and side * (row.close - eq) < 0
                and side * (getattr(row, "high" if side == 1 else "low") - eq) >= -touch
                and rejection_wick >= width * float(settings.get("rejection_wick_fraction", 0.5))
                and all(side * (candle.close - eq) <= 0 for candle in after)
            )
            trade_side = -side
            invalidation = eq
            stop = max(row.high, eq) if trade_side == -1 else min(row.low, eq)
        else:
            trade_side = side
            invalidation = boundary
            stop = sweep.extreme
            eq_breaks = [position for position, candle in enumerate(after) if side * (candle.close - eq) > 0]
            if not eq_breaks:
                return None
            first_break = eq_breaks[0]
            if variant == "continuation":
                valid = first_break == len(after) - 1 and side * (previous.close - eq) <= 0
            elif variant == "a_tier":
                valid = first_break == len(after) - 1 and abs(previous.close - eq) <= touch and side * (row.close - previous.close) > 0
            else:
                hold = int(settings.get("hold_candles", 2))
                wick_limit = float(settings.get("hold_wick_tolerance_acs", 0.25)) * row.acs
                retest = after[first_break + 1:]
                tests = [position for position, candle in enumerate(retest)
                         if -wick_limit <= side * (getattr(candle, wick) - eq) <= touch]
                valid = bool(tests) and len(retest) - tests[0] == hold and all(
                    side * (candle.close - eq) > 0 and side * (getattr(candle, wick) - eq) >= -wick_limit
                    for candle in retest[tests[0]:]
                )
        if not valid:
            return None

        targets = (high, row.pivot, eq, row.r1, row.pdh) if trade_side == 1 else (low, row.pivot, eq, row.s1, row.pdl)
        stop_pips = float(settings.get("gold_stop", 50.0) if instrument.symbol == "XAUUSD" else settings.get("index_stop", 30.0))
        fractions = (float(settings.get("partial_1_percent", 50.0)), float(settings.get("partial_2_percent", 25.0)))
        if any(not 0 <= amount < 100 for amount in fractions) or sum(fractions) >= 100:
            raise ValueError("Grabber partials must leave some size for the runner.")
        fallback = (float(settings.get("fallback_partial_r", 1.0)),
                    float(settings.get("fallback_close_r", 2.0)), float(settings.get("fallback_runner_r", 3.0)))
        if not 0 < fallback[0] < fallback[1] < fallback[2] < float("inf"):
            raise ValueError("Grabber fallback targets must be positive, finite, and increasing.")
        signal = asia_signal(
            "two_gs_grabber", variant, row, trade_side, instrument, settings, structural_stop=stop,
            target_levels=targets, invalidation=invalidation, fixed_stop=stop_pips,
            partial_percentages=fractions, fallback=fallback,
            reasons=("Asia retest", "Sweep reclaimed", "EQ confirmation"),
        )
        if signal is not None:
            signal.definition_parameters["eq_retrace_exit"] = bool(settings.get("eq_retrace_exit", False))
            signal.partial_targets_from_levels = True
        return signal
    return None
