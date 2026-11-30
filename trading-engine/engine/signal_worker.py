"""One worker for the parallel signal search. Run as: python -m engine.signal_worker ...

It reads the candles, asks the strategy about every candle in its slice exactly the way
the simulator would (same candles, same time, same symbol) and saves the signals it finds.
"""

import pickle
import sys

import pandas as pd

from data.timeframes import TIMEFRAME_LENGTHS
from strategies.base import BarContext
from strategies.registry import build_strategy


def main(arguments):
    candles_path, output_path, strategy_id, timeframe, variant, symbol, start, end = arguments
    candles = pd.read_parquet(candles_path)
    strategy = build_strategy(
        strategy_id,
        timeframe,
        None if variant == "-" else variant,
        symbol,
    )
    length = TIMEFRAME_LENGTHS[timeframe.upper()]
    found = {}
    for index in range(int(start), int(end)):
        context = BarContext(
            df=candles.iloc[: index + 1],
            current_time=candles["time"].iloc[index].to_pydatetime() + length,
            symbol=symbol,
        )
        signal = strategy.on_bar(context)
        if signal is not None:
            found[index] = signal
    with open(output_path, "wb") as handle:
        pickle.dump(found, handle)


if __name__ == "__main__":
    main(sys.argv[1:])
