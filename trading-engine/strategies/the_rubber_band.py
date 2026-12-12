"""2GS S15. Trade a reversal of an accelerating stretch back toward VWAP."""

from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from strategies.the_flip import FlipReplay, playbook_inputs
from strategies.two_gs_asia import asia_signal


def prepare_replay(candles, timeframe, symbol, parameters, *, events=None):
    settings = {"sl_mode": "structural", **parameters}
    data, assumptions = playbook_inputs(candles, timeframe, symbol, settings, events)
    window = int(settings.get("rb_grind_bars", 3))
    if window < 2:
        raise ValueError("The Rubber Band grind must cover at least two candles.")
    max_risk = float(settings.get("rb_size_mult", 0.5))
    if not 0 < max_risk <= 1:
        raise ValueError("The Rubber Band size multiplier must be above zero and at most one.")
    instrument = get_instrument_spec(symbol)
    width = TIMEFRAME_LENGTHS[timeframe]
    contiguous = data["time"].diff().eq(width).rolling(window + 1).sum().eq(window + 1)
    gap = data["ema"] - data["vwap"]
    body = data["close"] - data["open"]
    ranges = data["high"] - data["low"]
    acceleration = float(settings.get("rb_acceleration_multiple", 1.5))
    strong_body = float(settings.get("volume_body_fraction", 0.6))
    can_fight_trend = bool(settings.get("rb_allow_trend_day", False))
    entries = {}
    for side in (1, -1):
        stretch = -side * gap
        delta = stretch.diff()
        grind = delta.shift(2).gt(0).rolling(window - 1).sum().eq(window - 1)
        impulse = delta.shift().gt(acceleration * delta.shift(2).rolling(window - 1).mean())
        reversal = (
            (side * (data["close"] - data["ema"])).gt(0)
            & (side * (data["close"].shift() - data["ema"].shift())).le(0)
            & (side * (data["vwap"] - data["close"])).gt(0)
            & (side * body).ge(strong_body * ranges)
            & ranges.gt(0)
        )
        eligible = (
            data["entry_allowed"] & ~data["playbook_chop"] & contiguous
            & data["far"].shift(fill_value=False) & grind & impulse & reversal
        )
        if not can_fight_trend:
            eligible &= data["trend"].ne(-side) & data["trend"].shift().ne(-side)
        for index in data.index[eligible]:
            row = data.iloc[index]
            recent = data.iloc[index - window:index + 1]
            extreme = recent["low"].min() if side == 1 else recent["high"].max()
            candidate = asia_signal(
                "the_rubber_band", "2gs_v1_1", row, side, instrument, settings,
                structural_stop=extreme, target_levels=(row.vwap,), invalidation=None,
                fixed_stop=float(settings.get("rb_fixed_stop", 50.0)),
                reasons=("Accelerating VWAP stretch", "Close back through the EMA"),
            )
            if candidate is not None:
                candidate.session = "London" if symbol == "XAUUSD" else "New York"
                candidate.risk_multiplier = max_risk
                entries[row.closed_at.to_pydatetime()] = candidate
    return FlipReplay(entries, {}, assumptions)
