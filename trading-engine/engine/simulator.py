"""Chronological, single-symbol historical trade simulation."""

import math
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

from broker.costs import calculate_round_trip_commission
from broker.fill import market_fill_price
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction, Signal, Trade, TradeExit
from risk_management import (
    AccountRiskState,
    ProposedTradeRisk,
    assess_trade_risk,
    limits_for_balance,
)
from strategies.base import BarContext, Strategy


@dataclass(frozen=True)
class BacktestConfig:
    pip_size: float = 0.0001
    pip_value_per_lot: float = 10.0
    spread_pips: float = 1.0
    # This instrument's normal spread in its own pips. A strategy's max_spread_pips is
    # written in FX pips, so on gold/indices/crypto the plain number would reject every
    # signal. When supplied, the cap is never tighter than twice the normal spread.
    normal_spread_pips: Optional[float] = None
    slippage_pips: float = 0.0
    commission_per_lot_per_side: float = 7.0
    atr_period: int = 14
    minimum_lots: float = 0.01
    lot_step: float = 0.01
    maximum_lots: Optional[float] = None
    exit_mode: str = "atr_comparison"
    # ON: use the live bot's rules (risk tiers, two trades a day, daily loss stop).
    # OFF: use the single risk_percent supplied for the run, with no daily limits.
    apply_live_risk_rules: bool = True
    # "All possible trades" mode leaves these None: no daily cap and no loss stop.
    # "Follows the rules" mode supplies the cap and the loss stop (2% by default).
    # None means "no limit", not zero, so a missing setting never silently blocks.
    max_daily_trades: Optional[int] = None
    daily_loss_limit_percent: Optional[float] = None
    max_session_trades: Optional[int] = None
    max_session_loss_r: Optional[float] = None
    max_daily_losing_trades: Optional[int] = None
    quote_to_usd_rate_at: Optional[Callable[[datetime], Optional[float]]] = field(
        default=None,
        repr=False,
        compare=False,
    )
    quote_currency: str = "USD"
    conversion_symbol: Optional[str] = None
    conversion_operation: Optional[str] = None
    conversion_rate_timing: Optional[str] = None


def execution_spec_from_config(symbol: str, config: BacktestConfig) -> Dict[str, Any]:
    """Build the shared execution-spec representation used by backtest reports."""
    price_value_per_unit = config.pip_value_per_lot / config.pip_size
    return {
        "symbol": symbol,
        "quoteCurrency": config.quote_currency,
        "pipSize": config.pip_size,
        "unitsPerLot": price_value_per_unit,
        "priceValuePerUnit": price_value_per_unit,
        "pipValuePerLot": config.pip_value_per_lot,
        "minimumLots": config.minimum_lots,
        "lotStep": config.lot_step,
        "maximumLots": config.maximum_lots,
    }


@dataclass
class BacktestResult:
    starting_balance: float
    final_balance: float
    final_equity: float
    net_profit: float
    return_percent: float
    total_trades: int
    wins: int
    losses: int
    breakeven: int
    win_rate: float
    profit_factor: Optional[float]
    max_drawdown_percent: float
    expectancy_r: float
    trades: List[Trade]
    equity_curve: List[Dict[str, Any]]
    daily_equity: List[Dict[str, Any]]
    skipped_signals: List[Dict[str, Any]]
    assumptions: List[str]


class BacktestSimulator:
    """Replays closed bars and fills signals at the next bar's open."""

    def __init__(
        self,
        df: pd.DataFrame,
        strategy: Strategy,
        starting_balance: float,
        risk_percent: float,
        symbol: str = "EURUSD",
        config: Optional[BacktestConfig] = None,
    ) -> None:
        if not math.isfinite(starting_balance) or starting_balance <= 0:
            raise ValueError("starting_balance must be a positive finite number")
        if not math.isfinite(risk_percent) or not 0 < risk_percent <= 100:
            raise ValueError("risk_percent must be greater than 0 and no more than 100")

        self.config = config or BacktestConfig()
        self._validate_config(self.config)
        self.df = self._normalize_candles(df)
        self.strategy = strategy
        self.symbol = symbol.upper()
        self.timeframe = str(getattr(strategy, "timeframe", "")).upper()
        if self.timeframe not in TIMEFRAME_LENGTHS:
            raise ValueError(f"Unsupported strategy timeframe: {self.timeframe}")

        supported_symbols = getattr(strategy, "symbols", None)
        if supported_symbols and self.symbol not in [item.upper() for item in supported_symbols]:
            raise ValueError(f"Strategy does not support {self.symbol}")

        self.starting_balance = float(starting_balance)
        self.risk_percent = float(risk_percent)
        self.balance = self.starting_balance
        self.equity = self.starting_balance
        self.closed_trades: List[Trade] = []
        self.open_trade: Optional[Trade] = None
        self.equity_curve: List[Dict[str, Any]] = []
        self._peak_equity = self.starting_balance
        self._risk_day = None
        self._daily_start_equity = self.starting_balance
        self._daily_trades = 0
        self.daily_equity: List[Dict[str, Any]] = []
        self.skipped_signals: List[Dict[str, Any]] = []
        self._atr_values = self._calculate_atr(self.df, self.config.atr_period)
        self._has_run = False

    @staticmethod
    def _validate_config(config: BacktestConfig) -> None:
        positive_values = {
            "pip_size": config.pip_size,
            "pip_value_per_lot": config.pip_value_per_lot,
            "minimum_lots": config.minimum_lots,
            "lot_step": config.lot_step,
        }
        for name, value in positive_values.items():
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{name} must be a positive finite number")
        if config.maximum_lots is not None and (
            not math.isfinite(config.maximum_lots)
            or config.maximum_lots < config.minimum_lots
        ):
            raise ValueError("maximum_lots must be finite and at least minimum_lots")
        if config.exit_mode not in ("strategy", "atr_comparison"):
            raise ValueError("exit_mode must be 'strategy' or 'atr_comparison'")
        if config.quote_to_usd_rate_at is not None:
            if not config.conversion_symbol or config.conversion_operation not in (
                "divide",
                "multiply",
            ):
                raise ValueError(
                    "Currency conversion requires a source symbol and a supported operation."
                )
            if not config.quote_currency or config.quote_currency == "USD":
                raise ValueError(
                    "Currency conversion requires a non-USD quote currency."
                )

        non_negative_values = {
            "spread_pips": config.spread_pips,
            "slippage_pips": config.slippage_pips,
            "commission_per_lot_per_side": config.commission_per_lot_per_side,
        }
        for name, value in non_negative_values.items():
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{name} must be a finite non-negative number")
        if config.atr_period < 1:
            raise ValueError("atr_period must be at least 1")
        if config.max_daily_trades is not None and (
            isinstance(config.max_daily_trades, bool)
            or not isinstance(config.max_daily_trades, int)
            or config.max_daily_trades < 0
        ):
            raise ValueError("max_daily_trades must be a non-negative whole number or None")
        if config.daily_loss_limit_percent is not None and (
            not math.isfinite(config.daily_loss_limit_percent)
            or config.daily_loss_limit_percent < 0
        ):
            raise ValueError("daily_loss_limit_percent must be a non-negative number or None")

    @staticmethod
    def _normalize_candles(df: pd.DataFrame) -> pd.DataFrame:
        if not isinstance(df, pd.DataFrame) or df.empty:
            raise ValueError("Candle data must be a non-empty DataFrame")

        candles = df.copy()
        if "time" not in candles.columns and "timestamp" in candles.columns:
            candles = candles.rename(columns={"timestamp": "time"})

        required_columns = ["time", "open", "high", "low", "close"]
        missing_columns = [name for name in required_columns if name not in candles.columns]
        if missing_columns:
            raise ValueError(f"Missing candle columns: {', '.join(missing_columns)}")

        candles["time"] = pd.to_datetime(candles["time"], utc=True, errors="coerce")
        if candles["time"].isna().any():
            raise ValueError("Candle times must all be valid UTC timestamps")

        for name in ["open", "high", "low", "close"]:
            candles[name] = pd.to_numeric(candles[name], errors="coerce")
        price_values = candles[["open", "high", "low", "close"]].to_numpy(dtype=float)
        if not np.isfinite(price_values).all():
            raise ValueError("Candle prices must all be finite numbers")
        if (price_values <= 0).any():
            raise ValueError("Candle prices must be positive")

        candles = candles.sort_values("time").reset_index(drop=True)
        if candles["time"].duplicated().any():
            raise ValueError("Candle timestamps must be unique")
        if (
            (candles["high"] < candles["low"]).any()
            or (candles["high"] < candles["open"]).any()
            or (candles["high"] < candles["close"]).any()
            or (candles["low"] > candles["open"]).any()
            or (candles["low"] > candles["close"]).any()
        ):
            raise ValueError("Candle high and low values do not contain open and close")

        return candles

    @staticmethod
    def _calculate_atr(candles: pd.DataFrame, period: int) -> pd.Series:
        previous_close = candles["close"].shift(1)
        true_range = pd.concat(
            [
                candles["high"] - candles["low"],
                (candles["high"] - previous_close).abs(),
                (candles["low"] - previous_close).abs(),
            ],
            axis=1,
        ).max(axis=1)
        return true_range.rolling(window=period, min_periods=period).mean()

    def _roll_live_risk_day(self, timestamp: datetime) -> None:
        """Start a new risk day when the UTC date changes, like the live bot does."""
        day = timestamp.date()
        if day == self._risk_day:
            return
        self._risk_day = day
        self._daily_start_equity = self.equity
        self._daily_trades = 0

    def _record_skipped_signal(
        self,
        signal: Signal,
        signal_time: datetime,
        reason: str,
        message: Optional[str] = None,
    ) -> None:
        skipped = {
            "signal_time": signal_time,
            "direction": signal.direction.value,
            "reason": reason,
        }
        if message is not None:
            skipped["message"] = message
        self.skipped_signals.append(skipped)

    def _quote_to_usd_rate(self, timestamp: datetime) -> Optional[float]:
        if self.config.quote_to_usd_rate_at is None:
            return 1.0
        rate = self.config.quote_to_usd_rate_at(timestamp)
        if rate is None:
            return None
        if isinstance(rate, bool) or not math.isfinite(rate) or rate <= 0:
            raise ValueError("Currency conversion rates must be positive finite numbers.")
        return float(rate)

    def _open_position(
        self,
        signal: Signal,
        atr: float,
        signal_time: datetime,
        entry_bar: pd.Series,
    ) -> Optional[Trade]:
        if self.open_trade is not None:
            self._record_skipped_signal(signal, signal_time, "position_already_open")
            return None
        if not math.isfinite(atr) or atr <= 0:
            self._record_skipped_signal(signal, signal_time, "atr_not_ready")
            return None
        spread_limit = signal.max_spread_pips
        normal_spread = self.config.normal_spread_pips
        if normal_spread is not None and math.isfinite(normal_spread) and normal_spread > 0:
            # Keep the strategy's limit, but never below twice this instrument's normal
            # spread: an FX-pip number cannot describe a wider-spread instrument.
            spread_limit = max(spread_limit, 2.0 * normal_spread)
        if self.config.spread_pips > spread_limit:
            self._record_skipped_signal(signal, signal_time, "spread_above_strategy_limit")
            return None
        if self.config.exit_mode == "atr_comparison" and (
            signal.sl_atr_multiple <= 0 or signal.tp_atr_multiple <= 0
        ):
            self._record_skipped_signal(signal, signal_time, "invalid_atr_multiple")
            return None

        entry_mid = float(entry_bar.open)
        direction = signal.direction
        entry_side = direction
        entry_price = market_fill_price(
            entry_mid,
            entry_side,
            self.config.pip_size,
            self.config.spread_pips,
            self.config.slippage_pips,
        )
        entry_time = entry_bar.time.to_pydatetime()
        allow_entry = getattr(self.strategy, "allow_entry", None)
        if allow_entry is not None and not allow_entry(signal_time, signal.direction, self.closed_trades):
            self._record_skipped_signal(signal, signal_time, "strategy_attempt_limit")
            return None
        max_session_trades = self.config.max_session_trades
        max_session_loss = self.config.max_session_loss_r
        max_daily_losses = self.config.max_daily_losing_trades
        if max_session_trades is not None or max_session_loss is not None or max_daily_losses is not None:
            daily = []
            for closed in reversed(self.closed_trades):
                if closed.entry_time.date() != entry_time.date():
                    break
                daily.append(closed)
            session = [closed for closed in daily if closed.session == signal.session]
            if max_daily_losses is not None and sum(closed.pnl < 0 for closed in daily) >= max_daily_losses:
                self._record_skipped_signal(signal, signal_time, "daily_losing_trade_limit")
                return None
            if max_session_trades is not None and len(session) >= max_session_trades:
                self._record_skipped_signal(signal, signal_time, "session_trade_limit")
                return None
            if max_session_loss is not None and sum(max(0, -closed.r_multiple) for closed in session) >= max_session_loss:
                self._record_skipped_signal(signal, signal_time, "session_loss_limit")
                return None
        conversion_rate = self._quote_to_usd_rate(entry_time)
        if conversion_rate is None:
            conversion_symbol = self.config.conversion_symbol or "the required pair"
            self._record_skipped_signal(
                signal,
                signal_time,
                "missing_conversion_rate",
                (
                    f"No completed {conversion_symbol} M1 candle was available at or "
                    f"before entry time {entry_time.isoformat()}; this trade was skipped."
                ),
            )
            return None
        target_prices = []
        managed_exit = (
            signal.partial_exit_percentages is not None
            and self.config.exit_mode != "atr_comparison"
        )
        if self.config.exit_mode == "atr_comparison":
            stop_distance = atr * signal.sl_atr_multiple
            target_distance = atr * signal.tp_atr_multiple
            if direction == Direction.BUY:
                stop_loss = entry_mid - stop_distance
                take_profit = entry_mid + target_distance
            else:
                stop_loss = entry_mid + stop_distance
                take_profit = entry_mid - target_distance
            trade_sl_mode = trade_tp_mode = "atr_comparison"
        else:
            if signal.sl_mode == "structural":
                stop_loss = signal.structural_stop_price or signal.stop_loss_price
                if stop_loss is None:
                    self._record_skipped_signal(signal, signal_time, "structural_stop_unavailable")
                    return None
            elif signal.sl_mode in ("fixed", "volatility_scaled", "adr"):
                stop_distance = signal.stop_distance
                if stop_distance is None or not math.isfinite(stop_distance) or stop_distance <= 0:
                    self._record_skipped_signal(signal, signal_time, "strategy_stop_distance_unavailable")
                    return None
                stop_loss = (
                    entry_mid - stop_distance
                    if direction == Direction.BUY
                    else entry_mid + stop_distance
                )
            else:
                self._record_skipped_signal(signal, signal_time, "unsupported_strategy_stop_mode")
                return None

            if signal.tp_mode == "open":
                take_profit = None
            elif signal.tp_mode == "structural":
                take_profit = signal.structural_target_price or signal.take_profit_price
                if signal.target_candidates or signal.use_r_fallback:
                    target_prices = signal.targets_ahead_of(entry_price, stop_loss)
                    if target_prices:
                        use_fallback = not any(
                            price in signal.target_candidates for price in target_prices
                        )
                        if signal.trail_after_first_target:
                            take_profit = target_prices[0]
                        else:
                            take_profit = target_prices[1] if use_fallback and not managed_exit else target_prices[-1]
                    else:
                        take_profit = None
                if take_profit is None:
                    self._record_skipped_signal(signal, signal_time, "structural_target_unavailable")
                    return None
            elif signal.tp_mode == "risk_multiple":
                multiple = signal.target_r_multiple
                if multiple is None or not math.isfinite(multiple) or multiple <= 0:
                    self._record_skipped_signal(signal, signal_time, "strategy_target_distance_unavailable")
                    return None
                side = 1 if direction == Direction.BUY else -1
                take_profit = entry_price + side * abs(entry_price - stop_loss) * multiple
            elif signal.tp_mode in ("fixed", "volatility_scaled", "adr"):
                target_distance = signal.target_distance
                if target_distance is None or not math.isfinite(target_distance) or target_distance <= 0:
                    self._record_skipped_signal(signal, signal_time, "strategy_target_distance_unavailable")
                    return None
                take_profit = (
                    entry_mid + target_distance
                    if direction == Direction.BUY
                    else entry_mid - target_distance
                )
            else:
                self._record_skipped_signal(signal, signal_time, "unsupported_strategy_target_mode")
                return None
            trade_sl_mode = signal.sl_mode
            trade_tp_mode = signal.tp_mode

        side = 1 if direction == Direction.BUY else -1
        valid_levels = side * (entry_mid - stop_loss) > 0 and (
            take_profit is None or side * (take_profit - entry_mid) > 0
        )
        if not valid_levels:
            self._record_skipped_signal(signal, signal_time, "stop_or_target_not_valid_at_entry")
            return None

        stop_distance = abs(entry_mid - stop_loss)
        target_distance = abs(take_profit - entry_mid) if take_profit is not None else 0.0

        if stop_loss <= 0 or (take_profit is not None and take_profit <= 0):
            self._record_skipped_signal(signal, signal_time, "invalid_stop_or_target")
            return None

        commission_per_lot = calculate_round_trip_commission(
            1.0,
            self.config.commission_per_lot_per_side,
        )
        if self.config.quote_to_usd_rate_at is None:
            round_trip_cost_per_lot = (
                (self.config.spread_pips / 2 + 2 * self.config.slippage_pips)
                * self.config.pip_value_per_lot
                + commission_per_lot
            )
            stop_risk_per_lot = (
                stop_distance / self.config.pip_size * self.config.pip_value_per_lot
                + round_trip_cost_per_lot
            )
        else:
            quote_cost_per_lot = (
                self.config.spread_pips / 2 + 2 * self.config.slippage_pips
            ) * self.config.pip_value_per_lot
            stop_risk_per_lot = (
                stop_distance / self.config.pip_size * self.config.pip_value_per_lot
                + quote_cost_per_lot
            ) * conversion_rate + commission_per_lot
        risk_limits = None
        if self.config.apply_live_risk_rules:
            self._roll_live_risk_day(entry_time)
            risk_limits = limits_for_balance(self.equity)
            risk_percent = risk_limits.max_risk_per_trade_percent
        else:
            risk_percent = self.risk_percent
        risk_multiplier = signal.risk_multiplier
        if not math.isfinite(risk_multiplier) or not 0 < risk_multiplier <= 1:
            self._record_skipped_signal(signal, signal_time, "invalid_risk_multiplier")
            return None
        scale_fractions = signal.scale_in_fractions if self.config.exit_mode == "strategy" else ()
        if any(not math.isfinite(fraction) or not 0 < fraction < 1 for fraction in scale_fractions):
            self._record_skipped_signal(signal, signal_time, "invalid_scale_in_levels")
            return None
        scale_levels = sorted({entry_mid - side * stop_distance * fraction for fraction in scale_fractions},
                              reverse=side > 0)
        planned_fills = 1 + len(scale_levels)
        risk_budget = self.equity * risk_percent * risk_multiplier / 100
        raw_lots = risk_budget / (planned_fills * stop_risk_per_lot)
        lots = math.floor(raw_lots / self.config.lot_step + 1e-12) * self.config.lot_step
        if self.config.maximum_lots is not None:
            maximum_lots = (
                math.floor(self.config.maximum_lots / (planned_fills * self.config.lot_step) + 1e-12)
                * self.config.lot_step
            )
            lots = min(lots, maximum_lots)
        lots = round(lots, 8)
        if lots < self.config.minimum_lots:
            self._record_skipped_signal(signal, signal_time, "minimum_lot_exceeds_risk_budget")
            return None

        risk_cash = lots * stop_risk_per_lot
        # "All possible trades" mode: the caller may still ask for a daily cap or
        # a daily loss stop. None means no limit. The loss stop only blocks NEW
        # trades; it never closes an open position.
        if risk_limits is None and (
            self.config.max_daily_trades is not None
            or self.config.daily_loss_limit_percent is not None
        ):
            self._roll_live_risk_day(entry_time)
            if (
                self.config.max_daily_trades is not None
                and self._daily_trades >= self.config.max_daily_trades
            ):
                self._record_skipped_signal(
                    signal, signal_time, "max_daily_trades_reached",
                    "The daily trade cap was reached; this only blocks new trades.",
                )
                return None
            if self.config.daily_loss_limit_percent is not None and self._daily_start_equity > 0:
                daily_loss_percent = (
                    (self._daily_start_equity - self.equity)
                    / self._daily_start_equity
                    * 100.0
                )
                if daily_loss_percent >= self.config.daily_loss_limit_percent:
                    self._record_skipped_signal(
                        signal, signal_time, "daily_loss_stop",
                        "The daily loss stop was reached; it only blocks new trades, not open ones.",
                    )
                    return None
        if risk_limits is not None:
            assessment = assess_trade_risk(
                risk_limits,
                AccountRiskState(
                    equity=self.equity,
                    daily_start_equity=self._daily_start_equity,
                    trades_today=self._daily_trades,
                    open_positions=0,
                ),
                ProposedTradeRisk(planned_loss_cash=risk_cash),
            )
            failed = next(
                (check for check in assessment.checks if check.status != "PASS"), None
            )
            if failed is not None:
                reason = {
                    "Risk per trade": "risk_per_trade_limit",
                    "Daily loss": "daily_loss_stop",
                    "Daily trade count": "max_daily_trades_reached",
                    "Open positions": "position_already_open",
                }.get(failed.name, "live_risk_rules")
                self._record_skipped_signal(signal, signal_time, reason, failed.reason)
                return None
        partial_targets = []
        if managed_exit:
            side = 1 if direction == Direction.BUY else -1
            initial_risk = side * (entry_price - stop_loss)
            first_r, second_r, _ = signal.fallback_target_r_multiples or (1, 2, 3)
            first_price = (take_profit if signal.trail_after_first_target else
                           target_prices[0] if target_prices else entry_price + side * initial_risk * first_r)
            second_price = (
                target_prices[1] if signal.partial_targets_from_levels and len(target_prices) > 1
                else entry_price + side * initial_risk * second_r
            )
            if signal.partial_targets_from_levels and len(target_prices) == 1:
                second_price = take_profit
            prior_distance = 0.0
            for price, percent, label in zip(
                (first_price, second_price), signal.partial_exit_percentages, ("partial_1", "partial_2")
            ):
                distance = side * (price - entry_price)
                before_runner = take_profit is None or distance < side * (take_profit - entry_price)
                if percent and prior_distance < distance and (before_runner or signal.trail_after_first_target):
                    partial_targets.append((price, percent, label))
                    prior_distance = distance

        trade = Trade(
            id=f"trd-{len(self.closed_trades)}",
            symbol=self.symbol,
            direction=direction,
            session=signal.session,
            entry_time=entry_time,
            entry_price=entry_price,
            size_lots=lots,
            sl_price=stop_loss,
            tp_price=take_profit,
            signal_time=signal_time,
            entry_mid_price=entry_mid,
            risk_cash=risk_cash,
            sl_mode=trade_sl_mode,
            tp_mode=trade_tp_mode,
            stop_distance=stop_distance,
            target_distance=target_distance,
            target_prices=target_prices,
            managed_exit=managed_exit,
            partial_targets=partial_targets,
            break_even_rule=signal.break_even_rule if managed_exit else "none",
            daily_pivot=signal.daily_pivot,
            trail_after_first_target=signal.trail_after_first_target and bool(partial_targets),
            close_exit_level=signal.close_exit_level if self.config.exit_mode == "strategy" else None,
            scale_in_levels=scale_levels,
            scale_in_lots=lots if scale_levels else 0.0,
            scale_in_budget=risk_budget if scale_levels else 0.0,
            entry_fills=[(entry_time, entry_price, lots)] if scale_levels else [],
            entry_conversion_rate=(
                conversion_rate
                if self.config.quote_to_usd_rate_at is not None
                else None
            ),
        )
        self.open_trade = trade
        if risk_limits is not None or self.config.max_daily_trades is not None:
            self._daily_trades += 1
        return trade

    def _add_to_position(self, trade: Trade, candle) -> None:
        level = trade.scale_in_levels[0]
        side = 1 if trade.direction == Direction.BUY else -1
        mid = float(candle.open)
        if side * (mid - trade.sl_price) <= 0 or side * (mid - level) > 0:
            return
        timestamp = candle.time.to_pydatetime()
        conversion_rate = self._quote_to_usd_rate(timestamp)
        if conversion_rate is None:
            return
        lots = trade.scale_in_lots
        distance = abs(mid - trade.sl_price) / self.config.pip_size
        loss_per_lot = (
            (distance + self.config.spread_pips / 2 + 2 * self.config.slippage_pips)
            * self.config.pip_value_per_lot * conversion_rate
            + 2 * self.config.commission_per_lot_per_side
        )
        new_risk = trade.risk_cash + lots * loss_per_lot
        if new_risk > trade.scale_in_budget + 1e-8:
            return
        fill = market_fill_price(mid, trade.direction, self.config.pip_size, self.config.spread_pips,
                                 self.config.slippage_pips)
        total = round(trade.size_lots + lots, 8)
        trade.entry_mid_price = (trade.entry_mid_price * trade.size_lots + mid * lots) / total
        trade.entry_price = (trade.entry_price * trade.size_lots + fill * lots) / total
        trade.size_lots = total
        trade.risk_cash = new_risk
        trade.entry_fills.append((timestamp, fill, lots))
        trade.scale_in_levels.pop(0)
        # If the market gaps through multiple levels, wait for a fresh pullback
        # before adding another leg on a later candle.

    def _exit_for_bar(
        self,
        trade: Trade,
        candle: pd.Series,
        target: Optional[float] = None,
    ) -> Optional[Tuple[float, str, datetime]]:
        half_spread = self.config.spread_pips * self.config.pip_size / 2
        bar_open = float(candle.open)
        bar_high = float(candle.high)
        bar_low = float(candle.low)
        bar_time = candle.time.to_pydatetime()
        bar_close_time = bar_time + TIMEFRAME_LENGTHS[self.timeframe]

        stop = trade.entry_price if trade.break_even_active else trade.sl_price
        if trade.trailing_stop_price is not None:
            stop = (max if trade.direction == Direction.BUY else min)(stop, trade.trailing_stop_price)
        target = trade.tp_price if target is None else target
        if trade.direction == Direction.BUY:
            open_quote = bar_open - half_spread
            high_quote = bar_high - half_spread
            low_quote = bar_low - half_spread
            stop_hit_at_open = open_quote <= stop
            target_hit_at_open = target is not None and open_quote >= target
            stop_hit = low_quote <= stop
            target_hit = target is not None and high_quote >= target
            quote_to_mid = half_spread
        else:
            open_quote = bar_open + half_spread
            high_quote = bar_high + half_spread
            low_quote = bar_low + half_spread
            stop_hit_at_open = open_quote >= stop
            target_hit_at_open = target is not None and open_quote <= target
            stop_hit = high_quote >= stop
            target_hit = target is not None and low_quote <= target
            quote_to_mid = -half_spread

        if stop_hit_at_open:
            return bar_open, "stop_loss_gap", bar_time
        if target_hit_at_open:
            return bar_open, "take_profit_gap", bar_time
        if stop_hit and target_hit:
            trigger_quote = stop
            reason = "stop_loss_both_touched"
        elif stop_hit:
            trigger_quote = stop
            reason = "stop_loss"
        elif target_hit:
            trigger_quote = target
            reason = "take_profit"
        else:
            return None

        return trigger_quote + quote_to_mid, reason, bar_close_time

    def _process_exits(self, trade: Trade, candle) -> None:
        while trade.partial_targets:
            target, percent, label = trade.partial_targets[0]
            event = self._exit_for_bar(trade, candle, target)
            if event is None:
                break
            exit_mid, reason, exit_time = event
            if reason.startswith("stop_loss"):
                self._close_position(
                    trade, exit_mid, exit_time, "break_even_stop" if trade.break_even_active else reason
                )
                return
            trade.partial_targets.pop(0)
            step = self.config.lot_step
            lots = round(math.floor(trade.size_lots * percent / 100 / step + 1e-12) * step, 8)
            if lots >= self.config.minimum_lots and round(trade.remaining_lots - lots, 8) >= self.config.minimum_lots:
                self._close_position(trade, exit_mid, exit_time, label, lots)

        # A filled Playbook partial leaves the remaining volume on the EMA trail.
        trail_active = trade.trail_after_first_target and any(
            fill.reason == "partial_1" for fill in trade.exit_fills
        )
        target = None
        if trail_active:
            target = math.inf if trade.direction == Direction.BUY else -math.inf
        event = self._exit_for_bar(trade, candle, target)
        if event is not None:
            exit_mid, reason, exit_time = event
            if reason.startswith("stop_loss"):
                side = 1 if trade.direction == Direction.BUY else -1
                active_stop = trade.entry_price if trade.break_even_active else trade.sl_price
                if trade.trailing_stop_price is not None and side * (trade.trailing_stop_price - active_stop) > 0:
                    reason = "trailing_stop"
                elif trade.break_even_active:
                    reason = "break_even_stop"
            elif trade.managed_exit and reason.startswith("take_profit"):
                reason = "runner"
            self._close_position(trade, exit_mid, exit_time, reason)
            return

        close_time = candle.time.to_pydatetime() + TIMEFRAME_LENGTHS[self.timeframe]
        side = 1 if trade.direction == Direction.BUY else -1
        if trade.close_exit_level is not None and side * (float(candle.close) - trade.close_exit_level) < 0:
            self._close_position(trade, float(candle.close), close_time, "setup_invalidated")
            return
        close_exit = getattr(self.strategy, "close_exit", None)
        if self.config.exit_mode == "strategy" and close_exit is not None:
            reason = close_exit(close_time, trade.direction)
            if reason:
                self._close_position(trade, float(candle.close), close_time, reason if isinstance(reason, str) else "ema_close")
                return
        update_stop = getattr(self.strategy, "trailing_stop", None)
        if self.config.exit_mode == "strategy" and update_stop is not None:
            trail = update_stop(close_time, trade.direction)
            if trail is not None:
                prior_stop = trade.trailing_stop_price if trade.trailing_stop_price is not None else trade.sl_price
                if side * (float(candle.close) - trail) > 0 and side * (trail - prior_stop) > 0:
                    trade.trailing_stop_price = trail

        if not trade.break_even_active and trade.break_even_rule != "none":
            side = 1 if trade.direction == Direction.BUY else -1
            if trade.break_even_rule == "after_partial":
                triggered = bool(trade.exit_fills)
            elif trade.break_even_rule == "close_beyond_pivot":
                triggered = (
                    trade.daily_pivot is not None
                    and side * (float(candle.close) - trade.daily_pivot) > 0
                )
            elif trade.break_even_rule in ("80pct_of_target", "half_target") and trade.tp_price is None:
                triggered = False
            else:
                distance = (
                    (0.5 if trade.break_even_rule == "half_target" else 0.8) * side * (trade.tp_price - trade.entry_price)
                    if trade.break_even_rule in ("80pct_of_target", "half_target")
                    else side * (trade.entry_price - trade.sl_price)
                )
                favorable_mid = float(candle.high if side == 1 else candle.low)
                favorable_quote = favorable_mid - side * self.config.spread_pips * self.config.pip_size / 2
                triggered = side * (favorable_quote - trade.entry_price) >= distance
            if triggered:
                trade.break_even_active = True

    def _close_position(
        self,
        trade: Trade,
        exit_mid: float,
        exit_time: datetime,
        reason: str,
        lots: Optional[float] = None,
    ) -> None:
        position = trade
        exit_lots = position.remaining_lots if lots is None else lots
        trade = replace(position, size_lots=exit_lots)
        exit_side = Direction.SELL if trade.direction == Direction.BUY else Direction.BUY
        trade.exit_mid_price = exit_mid
        trade.exit_price = market_fill_price(
            exit_mid,
            exit_side,
            self.config.pip_size,
            self.config.spread_pips,
            self.config.slippage_pips,
        )
        trade.exit_time = exit_time

        direction_sign = 1.0 if trade.direction == Direction.BUY else -1.0
        if self.config.quote_to_usd_rate_at is None:
            trade.gross_pnl = (
                direction_sign
                * (exit_mid - trade.entry_mid_price)
                / self.config.pip_size
                * self.config.pip_value_per_lot
                * trade.size_lots
            )
            trade.spread_cost = (
                self.config.spread_pips
                * self.config.pip_value_per_lot
                * trade.size_lots
            )
            trade.slippage_cost = (
                2
                * self.config.slippage_pips
                * self.config.pip_value_per_lot
                * trade.size_lots
            )
        else:
            conversion_rate = self._quote_to_usd_rate(exit_time)
            if conversion_rate is None:
                raise RuntimeError(
                    f"No completed {self.config.conversion_symbol or 'conversion-pair'} "
                    f"M1 candle was available at or before exit time {exit_time.isoformat()}."
                )
            trade.exit_conversion_rate = conversion_rate
            trade.gross_pnl = (
                direction_sign
                * (exit_mid - trade.entry_mid_price)
                / self.config.pip_size
                * self.config.pip_value_per_lot
                * trade.size_lots
                * conversion_rate
            )
            trade.spread_cost = (
                self.config.spread_pips
                * self.config.pip_value_per_lot
                * trade.size_lots
                * conversion_rate
            )
            trade.slippage_cost = (
                2
                * self.config.slippage_pips
                * self.config.pip_value_per_lot
                * trade.size_lots
                * conversion_rate
            )
        trade.commission = calculate_round_trip_commission(
            trade.size_lots,
            self.config.commission_per_lot_per_side,
        )
        trade.pnl = (
            trade.gross_pnl
            - trade.spread_cost
            - trade.slippage_cost
            - trade.commission
        )
        if position.managed_exit:
            position.exit_fills.append(
                TradeExit(reason, exit_time, trade.exit_price, exit_lots, trade.pnl)
            )
        position.gross_pnl += trade.gross_pnl
        position.spread_cost += trade.spread_cost
        position.slippage_cost += trade.slippage_cost
        position.commission += trade.commission
        position.pnl += trade.pnl
        self.balance += trade.pnl
        if lots is None:
            position.exit_price = trade.exit_price
            position.exit_mid_price = trade.exit_mid_price
            position.exit_conversion_rate = trade.exit_conversion_rate
            position.exit_time = trade.exit_time
            position.exit_reason = reason
            position.r_multiple = position.pnl / position.risk_cash if position.risk_cash > 0 else 0.0
            self.equity = self.balance
            self.closed_trades.append(position)
            self.open_trade = None

    def _unrealized_pnl(self, close_mid: float, timestamp: datetime) -> float:
        trade = self.open_trade
        if trade is None:
            return 0.0

        direction_sign = 1.0 if trade.direction == Direction.BUY else -1.0
        if self.config.quote_to_usd_rate_at is None:
            gross_pnl = (
                direction_sign
                * (close_mid - trade.entry_mid_price)
                / self.config.pip_size
                * self.config.pip_value_per_lot
                * trade.remaining_lots
            )
            spread_cost = (
                self.config.spread_pips
                * self.config.pip_value_per_lot
                * trade.remaining_lots
            )
            slippage_cost = (
                2
                * self.config.slippage_pips
                * self.config.pip_value_per_lot
                * trade.remaining_lots
            )
        else:
            conversion_rate = self._quote_to_usd_rate(timestamp)
            if conversion_rate is None:
                raise RuntimeError(
                    f"No completed {self.config.conversion_symbol or 'conversion-pair'} "
                    f"M1 candle was available at or before equity time {timestamp.isoformat()}."
                )
            gross_pnl = (
                direction_sign
                * (close_mid - trade.entry_mid_price)
                / self.config.pip_size
                * self.config.pip_value_per_lot
                * trade.remaining_lots
                * conversion_rate
            )
            spread_cost = (
                self.config.spread_pips
                * self.config.pip_value_per_lot
                * trade.remaining_lots
                * conversion_rate
            )
            slippage_cost = (
                2
                * self.config.slippage_pips
                * self.config.pip_value_per_lot
                * trade.remaining_lots
                * conversion_rate
            )
        commission = calculate_round_trip_commission(
            trade.remaining_lots,
            self.config.commission_per_lot_per_side,
        )
        return gross_pnl - spread_cost - slippage_cost - commission

    def _record_equity(self, timestamp: datetime, close_mid: float) -> None:
        unrealized_pnl = self._unrealized_pnl(close_mid, timestamp)
        self.equity = self.balance + unrealized_pnl
        if self.config.apply_live_risk_rules:
            self._roll_live_risk_day(timestamp)
        # Keep the running peak instead of scanning the whole curve every candle. Scanning
        # made a long run cost grow with the square of the candle count, and the peak is
        # the same value either way.
        self._peak_equity = max(self._peak_equity, self.equity)
        peak = self._peak_equity
        drawdown_percent = (
            (peak - self.equity) / peak * 100
            if peak > 0
            else 0.0
        )
        self.equity_curve.append(
            {
                "time": timestamp,
                "balance": self.balance,
                "equity": self.equity,
                "unrealized_pnl": unrealized_pnl,
                "return_percent": (self.equity / self.starting_balance - 1) * 100,
                "drawdown_percent": drawdown_percent,
            }
        )

    def _build_daily_equity(self) -> List[Dict[str, Any]]:
        by_day: Dict[str, List[Dict[str, Any]]] = {}
        for point in self.equity_curve:
            day = point["time"].date().isoformat()
            by_day.setdefault(day, []).append(point)

        daily = []
        for day, points in sorted(by_day.items()):
            opening_equity = points[0]["equity"]
            closing_equity = points[-1]["equity"]
            daily.append(
                {
                    "date": day,
                    "open_equity": opening_equity,
                    "close_equity": closing_equity,
                    "pnl": closing_equity - opening_equity,
                    "return_percent": (
                        (closing_equity / opening_equity - 1) * 100
                        if opening_equity > 0
                        else 0.0
                    ),
                }
            )
        return daily

    def run(self) -> BacktestResult:
        if self._has_run:
            raise RuntimeError("A BacktestSimulator instance can only run once")
        self._has_run = True

        first_time = self.df.iloc[0]["time"].to_pydatetime()
        self.equity_curve.append(
            {
                "time": first_time,
                "balance": self.balance,
                "equity": self.equity,
                "unrealized_pnl": 0.0,
                "return_percent": 0.0,
                "drawdown_percent": 0.0,
            }
        )

        pending_signal: Optional[Tuple[Signal, float, datetime]] = None
        pending_add = False
        # itertuples builds one lightweight row per candle; iterrows built a pandas Series
        # for every candle, which was a large part of the replay time on long runs.
        for index, candle in enumerate(self.df.itertuples(index=False, name="Candle")):
            candle_time = candle.time.to_pydatetime()
            candle_close_time = candle_time + TIMEFRAME_LENGTHS[self.timeframe]
            opened_this_bar = False

            if self.open_trade is not None:
                if pending_add:
                    self._add_to_position(self.open_trade, candle)
                self._process_exits(self.open_trade, candle)
            pending_add = False

            if pending_signal is not None:
                signal, atr, signal_time = pending_signal
                if self.open_trade is None and self.equity > 0:
                    opened_this_bar = self._open_position(
                        signal,
                        atr,
                        signal_time,
                        candle,
                    ) is not None
                elif self.equity <= 0:
                    self._record_skipped_signal(signal, signal_time, "non_positive_equity")
                else:
                    self._record_skipped_signal(signal, signal_time, "position_already_open")
                pending_signal = None

            if opened_this_bar and self.open_trade is not None:
                self._process_exits(self.open_trade, candle)

            if index == len(self.df) - 1 and self.open_trade is not None:
                self._close_position(
                    self.open_trade,
                    float(candle.close),
                    candle_close_time,
                    "end_of_data",
                )

            self._record_equity(candle_close_time, float(candle.close))
            trade = self.open_trade
            if (trade is not None and trade.scale_in_levels
                    and not trade.break_even_active and not trade.exit_fills):
                side = 1 if trade.direction == Direction.BUY else -1
                level = trade.scale_in_levels[0]
                pending_add = side * (float(candle.open) - level) > 0 >= side * (float(candle.close) - level)

            # Copying the whole history every candle is slow on long runs, so a strategy that
            # replays saved signals (and never reads the candles) is given a view instead.
            # When the strategy never reads candles (a replay of saved signals), even that
            # view is skipped, because building it once per candle also cost real time.
            if getattr(self.strategy, "needs_candles", True):
                candles_so_far = self.df.iloc[: index + 1].copy()
            else:
                candles_so_far = self.df
            context = BarContext(
                df=candles_so_far,
                current_time=candle_close_time,
                symbol=self.symbol,
            )
            signal = self.strategy.on_bar(context)
            if signal is None:
                continue
            if not isinstance(signal, Signal):
                raise TypeError("Strategies must return engine.models.Signal or None")
            if not isinstance(signal.direction, Direction):
                raise TypeError("Signal direction must be a Direction")
            signal_values = (
                signal.sl_atr_multiple,
                signal.tp_atr_multiple,
                signal.max_spread_pips,
            )
            if not all(math.isfinite(value) for value in signal_values):
                raise ValueError("Signal values must all be finite numbers")
            if signal.max_spread_pips < 0:
                raise ValueError("Signal max_spread_pips must be non-negative")
            if index == len(self.df) - 1:
                self._record_skipped_signal(signal, candle_close_time, "no_next_bar_for_entry")
                continue
            if self.open_trade is not None:
                self._record_skipped_signal(signal, candle_close_time, "position_already_open")
                continue

            atr = float(self._atr_values.iloc[index])
            if not math.isfinite(atr) or atr <= 0:
                self._record_skipped_signal(signal, candle_close_time, "atr_not_ready")
                continue
            pending_signal = (signal, atr, candle_close_time)

        self.daily_equity = self._build_daily_equity()
        return self._build_result()

    def _build_result(self) -> BacktestResult:
        wins = [trade for trade in self.closed_trades if trade.pnl > 0]
        losses = [trade for trade in self.closed_trades if trade.pnl < 0]
        breakeven = len(self.closed_trades) - len(wins) - len(losses)
        gross_profit = sum(trade.pnl for trade in wins)
        gross_loss = abs(sum(trade.pnl for trade in losses))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else None
        max_drawdown_percent = max(
            (point["drawdown_percent"] for point in self.equity_curve),
            default=0.0,
        )
        expectancy_r = (
            sum(trade.r_multiple for trade in self.closed_trades) / len(self.closed_trades)
            if self.closed_trades
            else 0.0
        )
        net_profit = self.balance - self.starting_balance

        return BacktestResult(
            starting_balance=self.starting_balance,
            final_balance=self.balance,
            final_equity=self.equity,
            net_profit=net_profit,
            return_percent=(self.equity / self.starting_balance - 1) * 100,
            total_trades=len(self.closed_trades),
            wins=len(wins),
            losses=len(losses),
            breakeven=breakeven,
            win_rate=len(wins) / len(self.closed_trades) * 100 if self.closed_trades else 0.0,
            profit_factor=profit_factor,
            max_drawdown_percent=max_drawdown_percent,
            expectancy_r=expectancy_r,
            trades=list(self.closed_trades),
            equity_curve=list(self.equity_curve),
            daily_equity=list(self.daily_equity),
            skipped_signals=list(self.skipped_signals),
            assumptions=[
                f"Risk: {self.risk_percent:g}% of current equity per trade.",
                (
                    "Data range: "
                    f"{self.df.iloc[0]['time'].isoformat()} through "
                    f"{self.df.iloc[-1]['time'].isoformat()} "
                    f"({(self.df.iloc[-1]['time'] - self.df.iloc[0]['time']).days} days)."
                ),
                f"Spread: fixed at {self.config.spread_pips:g} pips.",
                f"Commission: ${self.config.commission_per_lot_per_side:g} per lot per side.",
                f"Slippage: fixed at {self.config.slippage_pips:g} pips per fill.",
                "Overnight swap is not modeled.",
                "Only one position is open at a time.",
                "When a bar touches both stop loss and take profit, stop loss is counted first.",
                "Signals use closed bars and enter at the next bar's open.",
                "Price gaps can cause stop losses to exceed the configured risk amount.",
                "Margin and leverage limits are not modeled.",
                "Market-condition analysis, setup grades, MAE/MFE, optimization, and robustness tests are not implemented.",
            ],
        )
