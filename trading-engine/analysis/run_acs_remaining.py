"""Finish the ACS study for the strategies that have not run yet, with SMALL output files.

Why this exists
---------------
Each finished pair currently writes a 100-300 MB partial file because it stores every
pooled trade for all 336 grid cells, and repeats all 336 cells for every market-condition
slice. Finishing the other strategies that way could take 20+ GB of disk and a lot of RAM.

This script runs the SAME study (acs_multiplier_study.run_incremental_study, unchanged:
same grid, same 70/30 split, same sample rules, same per-pair timeout) but drops those two
bulky parts before each result is saved and before it is kept in memory. Everything that
summarize_acs_partials.py reads (baseline, all 336 cells with choose/check metrics, the
pair recommendation, the per-condition recommendations) is still saved.

What is dropped
  - pooledOutcomes: every trade row for every cell (only used for a strategy-level
    fallback across instruments)
  - conditionRecommendations[*].cells: the 336 cells repeated for each condition
    (the recommendation for each condition is kept)

It does not edit acs_multiplier_study.py and does not write the combined
acs_multiplier_study.json/.md reports (so the earlier report is not overwritten).
Use summarize_acs_partials.py afterwards for the combined summary.

Usage (from the CODE folder, venv active):
    python trading-engine/analysis/run_acs_remaining.py
        runs the strategies that have not run yet
    python trading-engine/analysis/run_acs_remaining.py --only orb,vwap --timeout 10
        runs just those strategies
    python trading-engine/analysis/run_acs_remaining.py --slim-existing
        shrinks the existing big partial files in place (keeps all cells), then exits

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

from analysis import acs_multiplier_study as study  # noqa: E402

# Strategies that did not run (or only failed) in the first pass.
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

MIN_FREE_GB = 5.0
SLIM_THRESHOLD_MB = 20.0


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


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Finish the ACS study with small output files.")
    parser.add_argument("--only", help="comma-separated strategy ids (default: the remaining ones)")
    parser.add_argument("--timeout", type=float, default=10.0, help="minutes per pair for signal discovery")
    parser.add_argument("--slim-existing", action="store_true", help="shrink existing partial files, then exit")
    parser.add_argument("--partial-dir", type=Path, default=study.PARTIAL_REPORT_DIRECTORY)
    parser.add_argument("--force", action="store_true", help="run even with little free disk space")
    args = parser.parse_args(argv)

    partial_dir: Path = args.partial_dir
    if args.slim_existing:
        if not partial_dir.is_dir():
            print(f"Partial folder not found: {partial_dir}", file=sys.stderr)
            return 1
        return slim_existing(partial_dir)

    wanted = [s.strip() for s in args.only.split(",") if s.strip()] if args.only else list(REMAINING)
    unknown = [s for s in wanted if s not in study.STRATEGY_MODULES]
    if unknown:
        print(f"Unknown strategy id(s): {', '.join(unknown)}", file=sys.stderr)
        print(f"Known: {', '.join(study.STRATEGY_MODULES)}", file=sys.stderr)
        return 1

    partial_dir.mkdir(parents=True, exist_ok=True)
    free_gb = shutil.disk_usage(partial_dir).free / 1e9
    print(f"Free disk space: {free_gb:.1f} GB", flush=True)
    if free_gb < MIN_FREE_GB and not args.force:
        print(f"Less than {MIN_FREE_GB:.0f} GB free. Free some space or use --force.", file=sys.stderr)
        return 1

    install_slim_writer()
    selected = [(strategy_id, study.default_variant_for(strategy_id)) for strategy_id in wanted]
    print(
        f"Running {len(selected)} strategies, per-pair timeout {args.timeout:g} min. "
        "Finished pairs are saved as they complete and skipped on a rerun.",
        flush=True,
    )
    started = time.monotonic()
    result = study.run_incremental_study(
        strategies=selected,
        report_directory=None,  # do not overwrite the combined reports
        partial_directory=partial_dir,
        signal_timeout_minutes=args.timeout,
    )
    counts = result.get("pairCounts", {})
    print(
        f"\nFinished in {(time.monotonic() - started) / 60:.1f} min: "
        f"{counts.get('completed', 0)} completed, {counts.get('timedOut', 0)} timed out, "
        f"{counts.get('failed', 0)} failed.\n"
        "Now run: python trading-engine\\analysis\\summarize_acs_partials.py",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
