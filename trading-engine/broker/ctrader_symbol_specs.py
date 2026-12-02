"""Convert cTrader Forex symbol fields into the lot-sizing input."""

from typing import Optional, Protocol

from broker.lot_sizing import BrokerInstrumentSpec


class CTraderSymbolInfo(Protocol):
    symbol: str
    base_asset_id: int
    quote_asset_id: int
    digits: int
    pip_position: int
    lot_size_cents: int
    minimum_volume_cents: int
    volume_step_cents: int
    maximum_volume_cents: int
    maximum_exposure_cents: Optional[int]


def build_ctrader_forex_spec(
    symbol_info: CTraderSymbolInfo,
    deposit_asset_id: int,
    allow_undocumented_maximum_exposure_for_backtest: bool = False,
    allow_quote_currency_mismatch_for_backtest: bool = False,
) -> BrokerInstrumentSpec:
    """Build a cTrader contract spec while keeping live sizing fail-closed.

    Broker sizing stays fail-closed for maxExposure unless a historical backtest
    explicitly opts out because the field's unit is undocumented. Historical
    backtests may also opt into a separate, explicit quote-currency conversion.
    """
    symbol = getattr(symbol_info, "symbol", None)
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("cTrader symbol name must not be empty.")
    base_asset_id = getattr(symbol_info, "base_asset_id", None)
    quote_asset_id = getattr(symbol_info, "quote_asset_id", None)
    if (
        isinstance(base_asset_id, bool)
        or not isinstance(base_asset_id, int)
        or base_asset_id <= 0
        or isinstance(quote_asset_id, bool)
        or not isinstance(quote_asset_id, int)
        or quote_asset_id <= 0
        or isinstance(deposit_asset_id, bool)
        or not isinstance(deposit_asset_id, int)
        or deposit_asset_id <= 0
    ):
        raise ValueError("cTrader asset IDs must be positive.")
    if base_asset_id == quote_asset_id:
        raise ValueError("cTrader Forex base and quote assets must differ.")
    if (
        quote_asset_id != deposit_asset_id
        and not allow_quote_currency_mismatch_for_backtest
    ):
        raise ValueError(
            "Lot sizing is unavailable because the symbol quote asset differs "
            "from the account deposit asset and currency conversion is not connected."
        )
    maximum_exposure_cents = getattr(symbol_info, "maximum_exposure_cents", None)
    if (
        maximum_exposure_cents is not None
        and not allow_undocumented_maximum_exposure_for_backtest
    ):
        raise ValueError(
            "Lot sizing is unavailable because the broker's maxExposure limit "
            "is not included in this calculation."
        )

    units_per_lot = _volume_units_from_cents(
        "lotSize",
        getattr(symbol_info, "lot_size_cents", None),
    )
    minimum_volume_units = _volume_units_from_cents(
        "minVolume",
        getattr(symbol_info, "minimum_volume_cents", None),
    )
    volume_step_units = _volume_units_from_cents(
        "stepVolume",
        getattr(symbol_info, "volume_step_cents", None),
    )
    maximum_volume_units = _volume_units_from_cents(
        "maxVolume",
        getattr(symbol_info, "maximum_volume_cents", None),
    )
    if maximum_volume_units < minimum_volume_units:
        raise ValueError("cTrader volume limits are inconsistent.")

    return BrokerInstrumentSpec(
        symbol=symbol_info.symbol,
        tick_size=None,
        tick_value_per_lot=None,
        units_per_lot=units_per_lot,
        minimum_volume_units=minimum_volume_units,
        volume_step_units=volume_step_units,
        maximum_volume_units=maximum_volume_units,
        price_value_per_lot=float(units_per_lot),
    )


def _volume_units_from_cents(field_name: str, value: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or value <= 0
        or value % 100 != 0
    ):
        raise ValueError(
            f"cTrader {field_name} is missing or cannot be represented as whole volume units."
        )
    return value // 100
