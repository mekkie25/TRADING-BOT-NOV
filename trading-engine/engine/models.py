from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Optional, Dict, List, Tuple
from math import isfinite

class Direction(Enum):
    BUY = "BUY"
    SELL = "SELL"

class PositionSide(Enum):
    LONG = "LONG"
    SHORT = "SHORT"

@dataclass
class Signal:
    direction: Direction
    sl_atr_multiple: float = 1.5
    tp_atr_multiple: float = 3.0
    max_spread_pips: float = 2.0
    strategy_name: str = ""
    variant: str = "default"
    session: str = "unknown"
    sl_mode: str = "volatility_scaled"
    tp_mode: str = "volatility_scaled"
    time_limit_seconds: Optional[int] = None
    stop_distance: Optional[float] = None
    target_distance: Optional[float] = None
    stop_loss_price: Optional[float] = None
    take_profit_price: Optional[float] = None
    structural_stop_price: Optional[float] = None
    structural_target_price: Optional[float] = None
    average_candle_size: Optional[float] = None
    confluence_reasons: List[str] = field(default_factory=list)
    confluence_count: int = 0
    definition_parameters: Dict[str, object] = field(default_factory=dict)
    poc_source: Optional[str] = None
    target_candidates: List[float] = field(default_factory=list)
    fallback_target_r_multiples: List[float] = field(default_factory=list)
    partial_exit_percentages: Optional[Tuple[float, float]] = None
    break_even_rule: str = "none"
    daily_pivot: Optional[float] = None
    trail_after_first_target: bool = False
    close_exit_level: Optional[float] = None
    use_r_fallback: bool = False
    target_r_multiple: Optional[float] = None
    risk_multiplier: float = 1.0
    scale_in_fractions: Tuple[float, ...] = ()
    partial_targets_from_levels: bool = False

    def targets_ahead_of(self, entry: float, stop: float) -> List[float]:
        side = 1 if self.direction == Direction.BUY else -1
        levels = sorted(
            {price for price in self.target_candidates if isfinite(price) and side * (price - entry) > 0},
            reverse=side < 0,
        )
        if levels:
            return levels
        risk = side * (entry - stop)
        if risk <= 0:
            return []
        return [entry + side * risk * multiple for multiple in self.fallback_target_r_multiples]

@dataclass
class TradeExit:
    reason: str
    time: datetime
    price: float
    size_lots: float
    pnl: float


@dataclass
class Trade:
    id: str
    symbol: str
    direction: Direction
    entry_time: datetime
    entry_price: float
    size_lots: float
    sl_price: float
    tp_price: Optional[float]
    
    exit_time: Optional[datetime] = None
    exit_price: Optional[float] = None
    pnl: float = 0.0
    r_multiple: float = 0.0
    exit_reason: str = "" 
    signal_time: Optional[datetime] = None
    entry_mid_price: float = 0.0
    exit_mid_price: Optional[float] = None
    gross_pnl: float = 0.0
    spread_cost: float = 0.0
    slippage_cost: float = 0.0
    commission: float = 0.0
    risk_cash: float = 0.0
    strategy_name: str = ""
    strategy_variant: str = "default"
    session: str = "unknown"
    sl_mode: str = "volatility_scaled"
    tp_mode: str = "volatility_scaled"
    time_limit_seconds: Optional[int] = None
    average_candle_size: Optional[float] = None
    confluence_reasons: List[str] = field(default_factory=list)
    confluence_count: int = 0
    definition_parameters: Dict[str, object] = field(default_factory=dict)
    poc_source: Optional[str] = None
    entry_conversion_rate: Optional[float] = None
    exit_conversion_rate: Optional[float] = None
    stop_distance: float = 0.0
    target_distance: float = 0.0
    
    max_adverse_excursion: float = 0.0
    max_favorable_excursion: float = 0.0
    conditions: Dict[str, str] = field(default_factory=dict)
    target_prices: List[float] = field(default_factory=list)
    exit_fills: List[TradeExit] = field(default_factory=list)
    partial_targets: List[Tuple[float, float, str]] = field(default_factory=list)
    managed_exit: bool = False
    break_even_rule: str = "none"
    daily_pivot: Optional[float] = None
    break_even_active: bool = False
    trail_after_first_target: bool = False
    close_exit_level: Optional[float] = None
    trailing_stop_price: Optional[float] = None
    scale_in_levels: List[float] = field(default_factory=list)
    scale_in_lots: float = 0.0
    scale_in_budget: float = 0.0
    entry_fills: List[Tuple[datetime, float, float]] = field(default_factory=list)

    @property
    def remaining_lots(self) -> float:
        return round(self.size_lots - sum(fill.size_lots for fill in self.exit_fills), 8)

    @property
    def position_side(self) -> PositionSide:
        """Describe this trade's position side, not the market's direction."""
        if self.direction == Direction.BUY:
            return PositionSide.LONG
        return PositionSide.SHORT

@dataclass
class AccountState:
    balance: float
    equity: float
    margin_used: float = 0.0
