import math
from dataclasses import dataclass
from typing import Dict, Optional


def calculate_round_trip_commission(
    size_lots: float,
    commission_per_lot_per_side: float,
) -> float:
    """Return commission for opening and closing a position."""
    if not math.isfinite(size_lots) or size_lots < 0:
        raise ValueError("size_lots must be a finite non-negative number")
    if not math.isfinite(commission_per_lot_per_side) or commission_per_lot_per_side < 0:
        raise ValueError("commission must be a finite non-negative number")
    return size_lots * commission_per_lot_per_side * 2


@dataclass(frozen=True)
class InstrumentCostDefaults:
    """Realistic default costs for one instrument, in that instrument's own price.

    Spread and slippage are price distances (the same units as the candles), not pips,
    so they stay correct when the broker reports a different pip size for the same symbol.
    """

    spread_price: float
    slippage_price: float
    commission_per_lot_per_side: float


# Typical retail-account costs. FX and gold pay a commission; index and crypto contracts
# usually pay their cost in the spread only. These are starting values, not broker quotes.
DEFAULT_COSTS: Dict[str, InstrumentCostDefaults] = {
    "EURUSD": InstrumentCostDefaults(0.00010, 0.00002, 3.5),
    "GBPUSD": InstrumentCostDefaults(0.00012, 0.00003, 3.5),
    "AUDUSD": InstrumentCostDefaults(0.00012, 0.00003, 3.5),
    "USDJPY": InstrumentCostDefaults(0.010, 0.002, 3.5),
    "XAUUSD": InstrumentCostDefaults(0.30, 0.10, 3.5),
    "BTCUSD": InstrumentCostDefaults(20.0, 5.0, 0.0),
    "DAX": InstrumentCostDefaults(2.0, 0.5, 0.0),
    "US30": InstrumentCostDefaults(2.0, 0.5, 0.0),
    "NAS100": InstrumentCostDefaults(1.5, 0.5, 0.0),
}


@dataclass(frozen=True)
class ResolvedCosts:
    """Costs in the simulator's units: pips for spread and slippage, cash for commission."""

    spread_pips: float
    slippage_pips: float
    commission_per_lot_per_side: float


def default_spread_pips(symbol: str, pip_size: float) -> Optional[float]:
    """This instrument's normal spread, measured in its own pips.

    A strategy's max_spread_pips is written in FX pips (EURUSD's normal spread is
    about 1 pip). Gold, indices and crypto quote a normal spread of tens of their
    own pips, so one flat number rejects every signal on those instruments. Callers
    use this to keep the limit meaningful on every instrument.
    """
    if isinstance(pip_size, bool) or not math.isfinite(pip_size) or pip_size <= 0:
        return None
    defaults = DEFAULT_COSTS.get(symbol.strip().upper())
    if defaults is None:
        return None
    return defaults.spread_price / pip_size


def resolve_costs(
    symbol: str,
    pip_size: float,
    spread_pips: Optional[float] = None,
    commission_per_lot_per_side: Optional[float] = None,
    slippage_pips: Optional[float] = None,
) -> ResolvedCosts:
    """Use this instrument's defaults, replacing only the fields the run overrides."""
    if isinstance(pip_size, bool) or not math.isfinite(pip_size) or pip_size <= 0:
        raise ValueError("pip_size must be a positive finite number")
    normalized = symbol.strip().upper()
    defaults = DEFAULT_COSTS.get(normalized)
    if defaults is None:
        raise ValueError(
            f"No default costs are configured for {normalized}; supply spread, "
            "commission and slippage for this run."
        )

    def checked(value: Optional[float], name: str) -> Optional[float]:
        if value is None:
            return None
        if isinstance(value, bool) or not math.isfinite(float(value)) or float(value) < 0:
            raise ValueError(f"{name} must be a finite non-negative number")
        return float(value)

    spread_override = checked(spread_pips, "spread_pips")
    commission_override = checked(commission_per_lot_per_side, "commission_per_lot_per_side")
    slippage_override = checked(slippage_pips, "slippage_pips")
    return ResolvedCosts(
        spread_pips=(
            spread_override if spread_override is not None else defaults.spread_price / pip_size
        ),
        slippage_pips=(
            slippage_override if slippage_override is not None else defaults.slippage_price / pip_size
        ),
        commission_per_lot_per_side=(
            commission_override
            if commission_override is not None
            else defaults.commission_per_lot_per_side
        ),
    )