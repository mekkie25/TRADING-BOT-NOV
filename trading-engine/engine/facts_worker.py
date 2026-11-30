"""Builds saved market facts for one range of candles.

Run by the backtester, not by hand:
    python -m engine.facts_worker CANDLES FOLDER STEM SYMBOL TIMEFRAME LOOKBACK START END

The facts are built exactly the way the strategies build them on every candle
(same window, same closing time, same instrument spec), then saved as one part
in the facts cache folder.
"""

import sys

import pandas as pd

from broker.instrument_specs import get_instrument_spec
from data.timeframes import TIMEFRAME_LENGTHS
from engine import facts_cache
from strategies.context import build_market_facts


def main(arguments):
    candles_path, folder, stem, symbol, timeframe, lookback, start, end = arguments
    lookback = int(lookback)
    start = int(start)
    end = int(end)
    timeframe = timeframe.upper()

    candles = pd.read_parquet(candles_path)
    spec = get_instrument_spec(symbol)
    length = TIMEFRAME_LENGTHS[timeframe]
    t, w, c = facts_cache.candle_table(candles, lookback)
    times = candles["time"]

    facts_by_time = {}
    for index in range(start, end):
        window = candles.iloc[max(0, index + 1 - lookback) : index + 1]
        current_time = times.iloc[index].to_pydatetime() + length
        facts_by_time[int(t[index])] = build_market_facts(
            window, timeframe, current_time, spec
        )

    facts_cache.save_part(folder, stem, facts_by_time, t[start:end], w[start:end], c[start:end])


if __name__ == "__main__":
    main(sys.argv[1:])
