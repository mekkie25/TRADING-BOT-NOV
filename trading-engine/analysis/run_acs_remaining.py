"""Finish the ACS study with SMALL output files, on M15 (default) or M5 candles.

Runs the SAME study (acs_multiplier_study.run_incremental_study, unchanged) but drops the
two bulky parts (pooledOutcomes, per-condition cells) before each result is saved.
It does not edit acs_multiplier_study.py and does not write the combined reports.

Timeframe
  --timeframe M15 (default): exactly as before, results in reports/acs_partial.
  --timeframe M5: same study on 5-minute candles, results in reports/acs_partial_M5
  (M15 results are never read or overwritten). Default timeout is 30 min per pair and,
  unless --only is given, ALL strategies run. ACS lookbacks stay 14/20/50 candles, so on
  M5 they cover a third of the time they covered on M15.

Speed (both optional, neither changes strategy signals or the study's rules)
  --years 2023-2026   study only those years; earlier candles are kept as warm-up history,
                      and results go to their own folder so full-history files are never
                      reused by mistake.
  --lookbacks 20      test only these ACS lookbacks instead of 14/20/50.

Usage (from the CODE folder):
    .\\venv\\Scripts\\python.exe trading-engine\\analysis\\run_acs_remaining.py
    .\\venv\\Scripts\\python.exe trading-engine\\analysis\\run_acs_remaining.py --timeframe M5
    .\\venv\\Scripts\\python.exe trading-engine\\analysis\\run_acs_remaining.py --only orb,vwap
    .\\venv\\Scripts\\python.exe trading-engine\\analysis\\run_acs_remaining.py --timeframe M5 --years 2023-2026 --lookbacks 20
    .\\venv\\Scripts\\python.exe trading-engine\\analysis\\run_acs_remaining.py --slim-existing

Research output only - "Prototype - unverified".
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

ENGINE_DIR = Path(__file__).resolve().parents[1]
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))

import pandas as pd  # noqa: E402

from analysis import acs_multiplier_study as study  # noqa: E402

# Strategies that did not run (or only failed) in the first M15 pass.
# all_time_high is left out: it needs an ath_price level that is not configured.
REMAINING = (
    "asia_breakout",
    "asia_fade",
    "cracker",
    "grabber",
    "grids",
    "intra_range",
    "oes",
    "orb",
    "orb_value_reversal",
    "power_ranger",
    "reversal",
    "value_area",
    "vwap",
    "ifvg",
)

SUPPORTED_TIMEFRAMES = ("M15", "M5")
DEFAULT_TIMEOUT_MINUTES = {"M15": 10.0, "M5": 30.0}
REPORTS_DIR = Path(study.PARTIAL_REPORT_DIRECTORY).parent

MIN_FREE_GB = 5.0
SLIM_THRESHOLD_MB = 20.0


def all_strategies() -> List[str]:
    """Every registered strategy except all_time_high."""
    return [strategy_id for strategy_id in study.STRATEGY_MODULES if strategy_id != "all_time_high"]


def partial_directory_for(timeframe: str) -> Path:
    """M15 keeps its original folder; M5 gets its own."""
    if timeframe == "M15":
        return Path(study.PARTIAL_REPORT_DIRECTORY)
    return REPORTS_DIR / f"acs_partial_{timeframe}"


def slim_record(record: Dict[str, Any]) -> bool:
    """Drop the two bulky parts in place. Returns True if anything was removed."""
    changed = False
    if record.pop("pooledOutcomes", None) is not None:
        changed = True
    result = record.get("result")
    if isinstance(result, dict):
        for item in result.get("conditionRecommendations") or []:
            if isinstance(item, dict) and item.pop("cells", None) is not None:
                changed = True
    if changed:
        record["slimmed"] = True
    return changed


def install_slim_writer() -> None:
    """Make the study save (and keep in memory) slim records."""
    original_writer = study._write_partial_result

    def slim_writer(path: Path, record: Dict[str, Any]) -> None:
        slim_record(record)  # in place, so the copy kept in memory is slim too
        original_writer(path, record)

    study._write_partial_result = slim_writer


def slim_existing(partial_dir: Path) -> int:
    files = sorted(partial_dir.glob("*.json"))
    saved_total = 0.0
    for index, path in enumerate(files, start=1):
        size_mb = path.stat().st_size / 1e6
        if size_mb < SLIM_THRESHOLD_MB:
            print(f"[{index}/{len(files)}] {path.name}: {size_mb:.1f} MB, already small", flush=True)
            continue
        print(f"[{index}/{len(files)}] {path.name}: {size_mb:.0f} MB ...", end=" ", flush=True)
        temporary = path.with_suffix(".json.slim.tmp")
        try:
            with path.open("r", encoding="utf-8") as handle:
                record = json.load(handle)
            if not isinstance(record, dict):
                raise ValueError("not a JSON object")
            status_before = record.get("status")
            slim_record(record)
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(record, handle, indent=2, allow_nan=False)
            record = None
            with temporary.open("r", encoding="utf-8") as handle:
                check = json.load(handle)  # must read back cleanly before we replace anything
            if check.get("status") != status_before:
                raise ValueError("status changed while slimming")
            new_mb = temporary.stat().st_size / 1e6
            os.replace(temporary, path)
            saved_total += size_mb - new_mb
            print(f"now {new_mb:.1f} MB", flush=True)
        except Exception as error:
            print(f"SKIPPED ({type(error).__name__}: {error}); file left unchanged", flush=True)
            if temporary.exists():
                temporary.unlink()
    print(f"\nDone. Freed about {saved_total / 1000:.1f} GB.", flush=True)
    return 0


def parse_years(text: Optional[str]) -> tuple:
    """'2023-2026' or '2024' -> (start of first day, end of last day) in UTC."""
    if not text:
        return None, None
    cleaned = text.strip().replace("/", "-")
    try:
        if "-" in cleaned:
            first, last = (part.strip() for part in cleaned.split("-", 1))
            start_year, end_year = int(first), int(last)
        else:
            start_year = end_year = int(cleaned)
    except ValueError as error:
        raise SystemExit(f'--years must look like "2023-2026" or "2024", got "{text}".')
    if start_year > end_year:
        raise SystemExit(f'--years start year must not be after the end year, got "{text}".')
    start = pd.Timestamp(f"{start_year:04d}-01-01", tz="UTC")
    end = pd.Timestamp(f"{end_year:04d}-12-31 23:59:59", tz="UTC")
    return start, end


def parse_pairs(text: Optional[str]) -> Optional[set]:
    """'orb:XAUUSD,vwap:EURUSD' -> {(strategy id, instrument), ...}."""
    if not text:
        return None
    pairs = set()
    for piece in text.split(","):
        piece = piece.strip()
        if not piece:
            continue
        if ":" not in piece:
            raise SystemExit(f'--pairs entries must look like "orb:XAUUSD", got "{piece}".')
        strategy_id, instrument = (part.strip() for part in piece.split(":", 1))
        if not strategy_id or not instrument:
            raise SystemExit(f'--pairs entries must name both parts, got "{piece}".')
        pairs.add((strategy_id, instrument.upper()))
    if not pairs:
        raise SystemExit("--pairs needs at least one strategy:instrument pair")
    return pairs


def parse_lookbacks(text: Optional[str]) -> tuple:
    """'20' or '14,20' -> a tuple of positive whole candle counts."""
    if not text:
        return ()
    values: List[int] = []
    for piece in text.split(","):
        piece = piece.strip()
        if not piece:
            continue
        try:
            value = int(piece)
        except ValueError:
            raise SystemExit(f'--lookbacks must be whole candle counts, got "{piece}".')
        if value <= 0:
            raise SystemExit(f"--lookbacks must be greater than zero, got {value}.")
        if value not in values:
            values.append(value)
    if not values:
        raise SystemExit("--lookbacks needs at least one number, e.g. --lookbacks 20")
    return tuple(values)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Finish the ACS study with small output files.")
    parser.add_argument("--only", help="comma-separated strategy ids (default: the remaining ones; all on M5)")
    parser.add_argument(
        "--timeframe",
        choices=SUPPORTED_TIMEFRAMES,
        default="M15",
        help="candle timeframe to study (default M15). M5 saves into reports/acs_partial_M5.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=None,
        help="minutes per pair for signal discovery (default 10 on M15, 30 on M5)",
    )
    parser.add_argument("--slim-existing", action="store_true", help="shrink existing partial files, then exit")
    parser.add_argument(
        "--years",
        default=None,
        help='study only these years, e.g. "2023-2026" or "2024" (default: all stored history)',
    )
    parser.add_argument(
        "--lookbacks",
        default=None,
        help='ACS lookback candles, comma separated, e.g. "20" (default: 14,20,50)',
    )
    parser.add_argument(
        "--pairs",
        default=None,
        help='exact strategy:instrument pairs, e.g. "orb:XAUUSD,vwap:EURUSD" (default: every pair)',
    )
    parser.add_argument("--partial-dir", type=Path, default=None, help="where partial results are saved")
    parser.add_argument("--force", action="store_true", help="run even with little free disk space")
    args = parser.parse_args(argv)

    timeframe: str = args.timeframe
    timeout_minutes: float = (
        args.timeout if args.timeout is not None else DEFAULT_TIMEOUT_MINUTES[timeframe]
    )
    period_start, period_end = parse_years(args.years)
    lookbacks = parse_lookbacks(args.lookbacks)
    pairs = parse_pairs(args.pairs)
    if args.partial_dir is not None:
        partial_dir: Path = args.partial_dir
    elif period_start is not None:
        # A different period must never reuse or overwrite full-history pair files.
        partial_dir = REPORTS_DIR / f"acs_partial_{timeframe}_{period_start.year}_{period_end.year}"
    else:
        partial_dir = partial_directory_for(timeframe)

    if args.slim_existing:
        if not partial_dir.is_dir():
            print(f"Partial folder not found: {partial_dir}", file=sys.stderr)
            return 1
        return slim_existing(partial_dir)

    if args.only:
        wanted = [s.strip() for s in args.only.split(",") if s.strip()]
    elif timeframe == "M15":
        wanted = list(REMAINING)
    else:
        wanted = all_strategies()
    if pairs is not None:
        pair_strategies = sorted({strategy_id for strategy_id, _ in pairs})
        unknown_pairs = [s for s in pair_strategies if s not in study.STRATEGY_MODULES]
        if unknown_pairs:
            print(f"Unknown strategy id(s) in --pairs: {', '.join(unknown_pairs)}", file=sys.stderr)
            print(f"Known: {', '.join(study.STRATEGY_MODULES)}", file=sys.stderr)
            return 1
        study.PAIR_FILTER = pairs
        wanted = [s for s in wanted if s in pair_strategies]
        if not wanted:
            print("--pairs only names strategies that --only did not select.", file=sys.stderr)
            return 1
    unknown = [s for s in wanted if s not in study.STRATEGY_MODULES]
    if unknown:
        print(f"Unknown strategy id(s): {', '.join(unknown)}", file=sys.stderr)
        print(f"Known: {', '.join(study.STRATEGY_MODULES)}", file=sys.stderr)
        return 1

    # The study reads these module-level settings each time it runs, so setting them here
    # switches the whole study without editing its rules or any strategy.
    study.TIMEFRAME = timeframe
    study.PERIOD_START = period_start
    study.PERIOD_END = period_end
    if lookbacks:
        study.ACS_LOOKBACKS = lookbacks

    partial_dir.mkdir(parents=True, exist_ok=True)
    free_gb = shutil.disk_usage(partial_dir).free / 1e9
    print(f"Timeframe: {timeframe}", flush=True)
    if period_start is not None:
        print(
            f"Period: {period_start.date()} to {period_end.date()} "
            f"(plus {study.PERIOD_WARMUP_CANDLES} candles of warm-up history)",
            flush=True,
        )
    else:
        print("Period: all stored history", flush=True)
    print(f"ACS lookbacks: {', '.join(str(v) for v in study.ACS_LOOKBACKS)} candles", flush=True)
    if pairs is not None:
        print(
            "Pairs: " + ", ".join(f"{s}:{i}" for s, i in sorted(pairs)),
            flush=True,
        )
    print(f"Saving results in: {partial_dir}", flush=True)
    print(f"Free disk space: {free_gb:.1f} GB", flush=True)
    if free_gb < MIN_FREE_GB and not args.force:
        print(f"Less than {MIN_FREE_GB:.0f} GB free. Free some space or use --force.", file=sys.stderr)
        return 1

    install_slim_writer()
    selected = [(strategy_id, study.default_variant_for(strategy_id)) for strategy_id in wanted]
    print(
        f"Running {len(selected)} strategies on {timeframe}, per-pair timeout {timeout_minutes:g} min. "
        "Finished pairs are saved as they complete and skipped on a rerun.",
        flush=True,
    )
    started = time.monotonic()
    result = study.run_incremental_study(
        symbols=tuple(sorted({instrument for _, instrument in pairs})) if pairs else study.INSTRUMENTS,
        strategies=selected,
        report_directory=None,  # do not overwrite the combined reports
        partial_directory=partial_dir,
        signal_timeout_minutes=timeout_minutes,
    )
    counts = result.get("pairCounts", {})
    summary_command = r".\venv\Scripts\python.exe trading-engine\analysis\summarize_acs_partials.py"
    if timeframe != "M15":
        summary_command += f' --partial-dir "{partial_dir}" --out-dir "{REPORTS_DIR / ("summary_" + timeframe)}"'
    print(
        f"\nFinished in {(time.monotonic() - started) / 60:.1f} min: "
        f"{counts.get('completed', 0)} completed, {counts.get('timedOut', 0)} timed out, "
        f"{counts.get('failed', 0)} failed.\n"
        f"Now run: {summary_command}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
