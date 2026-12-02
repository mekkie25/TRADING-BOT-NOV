"""One worker for the parallel signal search. Run as: python -m engine.signal_worker ...

It reads the candles, asks the strategy about every candle in its slice exactly the way
the simulator would (same candles, same time, same symbol) and saves the signals it finds.

When three extra arguments are given (LOOKBACK FOLDER PARTS) it uses the saved market
facts instead of rebuilding them on every candle: it loads the named parts from the facts
cache folder and only runs the strategy's own decision.

An optional last argument --parameters=FILE names a JSON file with changed strategy
settings. Without it the strategy runs with its own defaults, exactly as before.
"""

import json
import pickle
import sys

import pandas as pd

from data.timeframes import TIMEFRAME_LENGTHS
from engine import facts_cache
from knowledge.operational_definitions import average_candle_sizes_by_active_days
from strategies.base import BarContext
from strategies.registry import build_strategy

PARAMETERS_FLAG = "--parameters="
ACS_LOOKBACK_FLAG = "--acs-lookback-days="


def main(arguments):
    candles_path, output_path, strategy_id, timeframe, variant, symbol, start, end = arguments[:8]
    extra = arguments[8:]
    parameters_path = next(
        (item[len(PARAMETERS_FLAG):] for item in extra if item.startswith(PARAMETERS_FLAG)),
        None,
    )
    acs_lookback_days = int(
        next(
            (
                item[len(ACS_LOOKBACK_FLAG):]
                for item in extra
                if item.startswith(ACS_LOOKBACK_FLAG)
            ),
            "0",
        )
    )
    saved = [
        item
        for item in extra
        if not item.startswith(PARAMETERS_FLAG)
        and not item.startswith(ACS_LOOKBACK_FLAG)
    ]
    candles = pd.read_parquet(candles_path)
    strategy = build_strategy(
        strategy_id,
        timeframe,
        None if variant == "-" else variant,
        symbol,
        acs_lookback_days=acs_lookback_days,
    )
    if parameters_path:
        with open(parameters_path, "r", encoding="utf-8") as handle:
            strategy.parameters = json.load(handle)
    found = {}

    if saved:
        lookback = int(saved[0])
        if strategy.lookback_bars != lookback:
            raise RuntimeError(
                f"Saved market facts were built with a window of {lookback} candles, "
                f"but {strategy_id} uses {strategy.lookback_bars}."
            )
        names = [name for name in saved[2].split(",") if name]
        facts_by_time = facts_cache.load_parts(saved[1], names)
        t, _, _ = facts_cache.candle_table(candles, lookback)
        for index in range(int(start), int(end)):
            window = candles.iloc[max(0, index + 1 - lookback) : index + 1]
            signal = strategy.evaluate_with_facts(window, facts_by_time[int(t[index])], symbol)
            if signal is not None:
                found[index] = signal
    else:
        length = TIMEFRAME_LENGTHS[timeframe.upper()]
        if acs_lookback_days > 0:
            average_candle_sizes = average_candle_sizes_by_active_days(
                candles,
                acs_lookback_days,
            )
        for index in range(int(start), int(end)):
            average_candle_size = None
            if acs_lookback_days > 0:
                average_candle_size = float(average_candle_sizes[index])
            context = BarContext(
                df=candles.iloc[: index + 1],
                current_time=candles["time"].iloc[index].to_pydatetime() + length,
                symbol=symbol,
                average_candle_size=average_candle_size,
            )
            signal = strategy.on_bar(context)
            if signal is not None:
                found[index] = signal

    with open(output_path, "wb") as handle:
        pickle.dump(found, handle)


if __name__ == "__main__":
    main(sys.argv[1:])
