"""2GS S14. Join the first completed 9 EMA pullback after the session push."""

from math import isfinite

from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from engine.models import Direction
from strategies.the_flip import FlipReplay, playbook_inputs
from strategies.two_gs_asia import asia_signal


def prepare_replay(candles, timeframe, symbol, parameters, *, events=None):
    settings = {"sl_mode": "structural", "tp_mode": "open", **parameters}
    data, assumptions = playbook_inputs(candles, timeframe, symbol, settings, events)
    instrument = get_instrument_spec(symbol)
    push_acs = float(settings.get("ride_push_acs", 3.0))
    maximum = int(settings.get("max_pullback_number", 1))
    window = int(settings.get("ride_window_min", 60))
    first_minute = int(settings.get("ride_first_minute", 30))
    width = TIMEFRAME_LENGTHS[timeframe]
    symbols_session = "London" if symbol == "XAUUSD" else "New York"
    entries = {}
    exits = {}
    for _, session in data.loc[data["session_minute"].ge(0)].groupby("session_day"):
        if session["session_minute"].iat[0] != 0:
            continue
        session_open = session["open"].iat[0]
        side = 0
        pullbacks = 0
        previous = None
        for row in session.itertuples(index=False):
            stamp = row.closed_at.to_pydatetime()
            if row.close < row.ema:
                exits[stamp] = Direction.BUY
            elif row.close > row.ema:
                exits[stamp] = Direction.SELL
            if previous is not None and row.time - previous != width:
                side = 0
            previous = row.time
            if row.session_minute >= window:
                continue
            if not isfinite(row.acs) or row.acs <= 0:
                continue
            trend = int(row.trend)
            above_both = trend * (row.close - row.ema) > 0 and trend * (row.close - row.vwap) > 0
            if not side and trend and above_both and trend * (row.close - session_open) >= row.acs * push_acs:
                side = trend
                continue
            if not side:
                continue
            outside = side * (row.close - row.ema) > 0 and side * (row.close - row.vwap) > 0
            if not outside:
                side = 0
                continue
            extreme = row.low if side == 1 else row.high
            if side * (extreme - row.ema) <= 0 < side * (row.open - row.ema):
                pullbacks += 1
                if (pullbacks <= maximum and row.entry_allowed and trend == side and not row.far
                        and not row.playbook_chop and side * row.ema_slope > 0 and side * row.vwap_slope > 0
                        and row.session_minute + width.total_seconds() / 60 >= first_minute):
                    levels = (row.pdh, row.pre_high, row.session_high) if side == 1 else (row.pdl, row.pre_low, row.session_low)
                    candidate = asia_signal(
                        "the_ride", "2gs_v1_1", row, side, instrument, settings,
                        structural_stop=extreme, target_levels=levels, invalidation=None,
                        fixed_stop=float(settings.get("ride_fixed_stop", 50.0)),
                        reasons=("Session push", "First EMA pullback held"),
                    )
                    if candidate is not None:
                        candidate.session = symbols_session
                        entries[stamp] = candidate
    return FlipReplay(entries, exits, assumptions)
