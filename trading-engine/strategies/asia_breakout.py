"""Asia range breakout continuation, including the OI-OI variant."""

from typing import Dict, Optional

import pandas as pd

from broker.instrument_specs import InstrumentSpec
from engine.models import Direction, Signal
from knowledge.operational_definitions import volume_present
from strategies.common import make_signal
from strategies.two_gs_asia import asia_signal
from strategies.context import MarketFacts


VARIANTS = ("close_and_volume", "retest", "oi_oi")


def evaluate(
    candles: pd.DataFrame,
    facts: MarketFacts,
    instrument_spec: InstrumentSpec,
    parameters: Optional[Dict[str, object]] = None,
    variant: str = "close_and_volume",
) -> Optional[Signal]:
    if variant not in VARIANTS:
        raise ValueError(f"Unknown Asia breakout variant: {variant}.")
    if len(candles) < 3 or facts.average_candle_size is None:
        return None
    if not facts.asia.session_complete or facts.asia.high is None or facts.asia.low is None:
        return None
    if facts.session.name == "Asia":
        return None
    current = candles.iloc[-1]
    previous = candles.iloc[-2]
    if variant == "oi_oi":
        before_previous = candles.iloc[-3]
        bullish = (
            before_previous["close"] > facts.asia.high
            and previous["close"] <= facts.asia.high
            and current["close"] > facts.asia.high
        )
        bearish = (
            before_previous["close"] < facts.asia.low
            and previous["close"] >= facts.asia.low
            and current["close"] < facts.asia.low
        )
    elif variant == "retest":
        bullish = (
            previous["close"] > facts.asia.high
            and current["low"] <= facts.asia.high
            and current["close"] > facts.asia.high
        )
        bearish = (
            previous["close"] < facts.asia.low
            and current["high"] >= facts.asia.low
            and current["close"] < facts.asia.low
        )
    else:
        bullish = previous["close"] <= facts.asia.high and current["close"] > facts.asia.high
        bearish = previous["close"] >= facts.asia.low and current["close"] < facts.asia.low
    if bullish == bearish:
        return None

    # Check close-back-inside rejection
    if bool((parameters or {}).get("close_back_rejection", True)):
        if bullish and current["close"] < facts.asia.high:
            return None
        if bearish and current["close"] > facts.asia.low:
            return None

    direction = Direction.BUY if bullish else Direction.SELL
    if not volume_present(
        current,
        facts.average_candle_size,
        float((parameters or {}).get("volume_range_multiple", 1.5)),
        float((parameters or {}).get("volume_body_fraction", 0.6)),
    ):
        return None
    return make_signal(
        name="asia_breakout",
        variant=variant,
        direction=direction,
        candles=candles,
        facts=facts,
        instrument_spec=instrument_spec,
        parameters=parameters,
        structural_stop_price=(
            float(current["low"]) if bullish else float(current["high"])
        ),
        structural_target_price=(
            facts.previous_day.pivots.get("R1") if bullish
            else facts.previous_day.pivots.get("S1")
        ),
        default_stop=30,
        default_target=60,
        default_distance_unit="points",
    )


def evaluate_2gs(bars, low, high, first_side, first_close, sides_taken, instrument, variant, parameters):
    settings = dict(parameters)
    if not bars or not first_side or first_close is None:
        return None
    if settings.get("use_day_type_filter", True) and len(sides_taken) == 2:
        return None
    side = first_side
    boundary = high if side == 1 else low
    row = bars[-1]
    breakout_distance = float(settings.get("break_distance_acs", 0.0)) * row.acs
    if not (side * (row.close - boundary) > 0 and side * (row.close - boundary) >= breakout_distance):
        return None
    recent = list(bars)
    first = next((index for index, candle in enumerate(recent) if candle.time == first_close), None)
    if first is None:
        return None
    break_bar = recent[first]
    if not pd.notna(break_bar.acs) or break_bar.acs <= 0:
        return None
    if not volume_present(
        pd.Series(break_bar._asdict()), break_bar.acs,
        float(settings.get("volume_range_multiple", 1.5)),
        float(settings.get("volume_body_fraction", 0.6)),
    ):
        return None

    if variant == "close_and_volume":
        if row.time != first_close:
            return None
    elif variant == "oi_oi":
        if first != len(recent) - 3 or not low < recent[-2].close < high:
            return None
    else:
        retest = recent[first + 1:]
        if not retest or any(side * (candle.close - boundary) < 0 for candle in retest):
            return None
        allowance = float(settings.get("hold_wick_tolerance_acs", 0.25)) * row.acs
        touch = float(settings.get("touch_distance_acs", 0.25)) * row.acs
        wick = "low" if side == 1 else "high"
        first_test = next((index for index, candle in enumerate(retest)
                           if -allowance <= side * (getattr(candle, wick) - boundary) <= touch), None)
        confirm = int(settings.get("hold_candles", 2))
        if first_test is None or len(retest) - first_test != confirm or any(
            side * (getattr(candle, wick) - boundary) < -allowance for candle in retest[first_test:]
        ):
            return None

    targets = (row.r1, row.r2, row.pdh) if side == 1 else (row.s1, row.s2, row.pdl)
    target_choice = str(settings.get("breakout_target", "nearest"))
    if target_choice in ("r1_s1", "r2_s2", "prior_extreme"):
        targets = (targets[("r1_s1", "r2_s2", "prior_extreme").index(target_choice)],)
    elif target_choice == "adr":
        settings.setdefault("tp_mode", "adr")
    elif target_choice != "nearest":
        raise ValueError("Unknown Asia breakout target.")
    stop_pips = float(settings.get("gold_stop", 50.0) if instrument.symbol == "XAUUSD" else settings.get("index_stop", 30.0))
    structure = min(candle.low for candle in recent[first:]) if side == 1 else max(candle.high for candle in recent[first:])
    return asia_signal(
        "two_gs_asia_breakout", variant, row, side, instrument, settings, structural_stop=structure,
        target_levels=targets, invalidation=boundary, fixed_stop=stop_pips,
        reasons=("First Asia break", "Breakout volume"),
    )
