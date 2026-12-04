"""Summarise the ACS study partial result files into one small report.

Reads every reports/acs_partial/*.json file ONE AT A TIME (they can be ~100 MB each),
keeps only the small summary numbers, and writes:

    reports/acs_summary.md    human-readable tables
    reports/acs_summary.json  the same numbers, small enough to share

It does not rerun any strategy, does not touch the partial files, and needs no
extra packages. Research output only - "Prototype - unverified".

Usage (from the CODE folder, venv active):
    python trading-engine/analysis/summarize_acs_partials.py
Optional:
    --partial-dir PATH   where the partial files are
    --out-dir PATH       where acs_summary.md/.json are written
    --min-choose 100 --min-check 30 --thin 150
"""

from __future__ import annotations

import argparse
import gc
import json
import statistics
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

ENGINE_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PARTIAL_DIR = ENGINE_DIR / "reports" / "acs_partial"
DEFAULT_OUT_DIR = ENGINE_DIR / "reports"


def _num(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _fmt(value: Any, digits: int = 3) -> str:
    number = _num(value)
    return "-" if number is None else f"{number:.{digits}f}"


def _cell_label(cell: Dict[str, Any]) -> str:
    return (
        f"lookback {cell.get('acsLookbackCandles')}, {cell.get('stopMode')}, "
        f"stop {cell.get('stopFactor')} ACS, target {cell.get('targetFactor')} ACS"
    )


def summarise_record(
    path: Path,
    record: Dict[str, Any],
    min_choose: int,
    min_check: int,
) -> Dict[str, Any]:
    """Reduce one (possibly huge) partial record to a small dict."""
    row: Dict[str, Any] = {
        "file": path.name,
        "strategy": record.get("strategy"),
        "variant": record.get("variant"),
        "instrument": record.get("instrument"),
        "status": record.get("status", "unknown"),
        "reason": record.get("reason"),
        "elapsedSeconds": record.get("elapsedSeconds"),
        "tradesFound": record.get("tradesFound"),
        "specSource": record.get("specSource"),
        "sizeMB": round(path.stat().st_size / 1e6, 1),
    }
    if row["status"] != "complete":
        return row

    result = record.get("result") or {}
    baseline = result.get("baseline") or result.get("baselineStructural") or {}
    row["baseline"] = {
        "trades": baseline.get("trades"),
        "winRatePct": baseline.get("winRatePct"),
        "expectancyR": baseline.get("expectancyR"),
        "profitFactorR": baseline.get("profitFactorR"),
        "netR": baseline.get("netR"),
        "averageCostFractionR": baseline.get("averageCostFractionR"),
    }
    row["signalCount"] = result.get("signalCount")
    row["dataStart"] = result.get("dataStart")
    row["dataEnd"] = result.get("dataEnd")

    cells: List[Dict[str, Any]] = result.get("cells") or []
    row["cellsTested"] = len(cells)

    sample_ok: List[Dict[str, Any]] = []
    for cell in cells:
        choose = cell.get("choose") or {}
        check = cell.get("check") or {}
        if (choose.get("trades") or 0) >= min_choose and (check.get("trades") or 0) >= min_check:
            if _num(choose.get("expectancyR")) is not None and _num(check.get("expectancyR")) is not None:
                sample_ok.append(cell)
    row["cellsSampleOk"] = len(sample_ok)

    positive_check = [c for c in sample_ok if c["check"]["expectancyR"] > 0]
    positive_both = [c for c in positive_check if c["choose"]["expectancyR"] > 0]
    row["cellsPositiveCheck"] = len(positive_check)
    row["cellsPositiveBoth"] = len(positive_both)

    def compact(cell: Dict[str, Any]) -> Dict[str, Any]:
        choose, check = cell["choose"], cell["check"]
        return {
            "cell": _cell_label(cell),
            "chooseTrades": choose.get("trades"),
            "checkTrades": check.get("trades"),
            "chooseExpectancyR": choose.get("expectancyR"),
            "checkExpectancyR": check.get("expectancyR"),
            "checkWinRatePct": check.get("winRatePct"),
            "checkCI95R": check.get("expectancyConfidenceInterval95R"),
            "averageCostFractionR": (cell.get("all") or {}).get("averageCostFractionR"),
            "status": cell.get("recommendationStatus"),
        }

    ranked = sorted(sample_ok, key=lambda c: c["check"]["expectancyR"], reverse=True)
    row["topCheckCells"] = [compact(c) for c in ranked[:3]]

    # How much does the "best on the choose period" cell fall apart on the check period?
    if sample_ok:
        best_choose = max(sample_ok, key=lambda c: c["choose"]["expectancyR"])
        row["bestChooseCell"] = compact(best_choose)
        decay = [c["check"]["expectancyR"] - c["choose"]["expectancyR"] for c in sample_ok]
        row["medianCheckMinusChooseR"] = round(statistics.median(decay), 4)
        row["medianCheckExpectancyR"] = round(
            statistics.median(c["check"]["expectancyR"] for c in sample_ok), 4
        )

    recommendation = result.get("recommendation")
    if recommendation:
        row["recommendation"] = {
            "acsLookbackCandles": recommendation.get("acsLookbackCandles"),
            "stopMode": recommendation.get("stopMode"),
            "stopFactor": recommendation.get("stopFactor"),
            "targetFactor": recommendation.get("targetFactor"),
            "chooseExpectancyR": (recommendation.get("choose") or {}).get("expectancyR"),
            "checkExpectancyR": (recommendation.get("check") or {}).get("expectancyR"),
            "stableNeighbours": recommendation.get("stableNeighbourCount"),
        }

    # Conditions that earned their own recommendation (not just a fallback to pair level).
    conditions = []
    for item in result.get("conditionRecommendations") or []:
        if item.get("sourceLevel") == "condition" and item.get("recommendation"):
            rec = item["recommendation"]
            conditions.append(
                {
                    "dimension": item.get("dimension"),
                    "condition": item.get("condition"),
                    "stopFactor": rec.get("stopFactor"),
                    "targetFactor": rec.get("targetFactor"),
                    "checkExpectancyR": (rec.get("check") or {}).get("expectancyR"),
                }
            )
    row["conditionPlateaus"] = conditions
    return row


def load_all(partial_dir: Path, min_choose: int, min_check: int) -> List[Dict[str, Any]]:
    files = sorted(partial_dir.glob("*.json"))
    rows: List[Dict[str, Any]] = []
    for index, path in enumerate(files, start=1):
        size_mb = path.stat().st_size / 1e6
        print(f"[{index}/{len(files)}] {path.name} ({size_mb:.0f} MB)", flush=True)
        try:
            with path.open("r", encoding="utf-8") as handle:
                record = json.load(handle)
            if not isinstance(record, dict):
                raise ValueError("file does not contain a JSON object")
            rows.append(summarise_record(path, record, min_choose, min_check))
        except Exception as error:  # keep going, report the unreadable file
            rows.append(
                {
                    "file": path.name,
                    "status": "unreadable",
                    "reason": f"{type(error).__name__}: {error}",
                    "sizeMB": round(size_mb, 1),
                }
            )
        record = None  # free the big object before the next file
        gc.collect()
    return rows


def build_markdown(rows: List[Dict[str, Any]], args: argparse.Namespace) -> str:
    complete = [r for r in rows if r.get("status") == "complete"]
    problems = [r for r in rows if r.get("status") != "complete"]
    lines: List[str] = [
        "# ACS study summary",
        "",
        "**Prototype - unverified.** Built from the partial result files; nothing was re-run.",
        "",
        f"- Files read: {len(rows)} ({len(complete)} complete, {len(problems)} failed / timed out / unreadable)",
        f"- Sample rules: at least {args.min_choose} choose-period trades and {args.min_check} check-period trades per cell",
        f"- A baseline is THIN when it has fewer than {args.thin} trades",
        "",
    ]

    # 1. Baselines
    lines += [
        "## 1. Baselines (each strategy's own stop and target)",
        "",
        "| Strategy | Variant | Instrument | Trades | Win % | Expectancy R | Profit factor | Net R | Flag |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    ranked = sorted(
        complete,
        key=lambda r: (_num(r["baseline"].get("expectancyR")) if _num(r["baseline"].get("expectancyR")) is not None else -99),
        reverse=True,
    )
    for r in ranked:
        b = r["baseline"]
        thin = (b.get("trades") or 0) < args.thin
        lines.append(
            f"| {r['strategy']} | {r.get('variant') or 'default'} | {r['instrument']} | "
            f"{b.get('trades')} | {_fmt(b.get('winRatePct'), 1)} | {_fmt(b.get('expectancyR'))} | "
            f"{_fmt(b.get('profitFactorR'), 2)} | {_fmt(b.get('netR'), 1)} | {'THIN' if thin else ''} |"
        )
    positive_baselines = [
        r for r in complete
        if (_num(r["baseline"].get("expectancyR")) or -1) > 0 and (r["baseline"].get("trades") or 0) >= args.thin
    ]
    lines += [
        "",
        f"Baselines with positive expectancy and at least {args.thin} trades: **{len(positive_baselines)}** of {len(complete)}.",
        "",
    ]

    # 2. Plateau recommendations
    lines += ["## 2. Pairs where the ACS grid found a stable plateau", ""]
    with_rec = [r for r in complete if r.get("recommendation")]
    if with_rec:
        lines += [
            "| Strategy | Instrument | Lookback | Stop mode | Stop ACS | Target ACS | Choose R | Check R | Stable neighbours |",
            "|---|---|---:|---|---:|---:|---:|---:|---:|",
        ]
        for r in sorted(with_rec, key=lambda r: r["recommendation"].get("checkExpectancyR") or -99, reverse=True):
            rec = r["recommendation"]
            lines.append(
                f"| {r['strategy']} | {r['instrument']} | {rec['acsLookbackCandles']} | {rec['stopMode']} | "
                f"{rec['stopFactor']} | {rec['targetFactor']} | {_fmt(rec['chooseExpectancyR'])} | "
                f"{_fmt(rec['checkExpectancyR'])} | {rec['stableNeighbours']} |"
            )
    else:
        lines.append("**None.** No pair had a positive, adequately sampled, stable area in both periods.")
    lines.append("")

    # 3. Grid health per pair
    lines += [
        "## 3. Grid health per pair",
        "",
        "Cells with enough trades in both periods, and how many of them were positive in the check period.",
        "A strategy with no edge still shows some positive cells by luck, so read the last two columns together.",
        "",
        "| Strategy | Instrument | Cells tested | Enough trades | Positive in check | Positive in both | Median check R | Median (check minus choose) R |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
    ]
    for r in sorted(complete, key=lambda r: (r["strategy"], r["instrument"])):
        lines.append(
            f"| {r['strategy']} | {r['instrument']} | {r['cellsTested']} | {r['cellsSampleOk']} | "
            f"{r['cellsPositiveCheck']} | {r['cellsPositiveBoth']} | "
            f"{_fmt(r.get('medianCheckExpectancyR'))} | {_fmt(r.get('medianCheckMinusChooseR'))} |"
        )
    lines.append("")

    # 4. Top cells overall
    flat: List[Dict[str, Any]] = []
    for r in complete:
        for cell in r.get("topCheckCells", []):
            flat.append({"strategy": r["strategy"], "instrument": r["instrument"], **cell})
    flat.sort(key=lambda c: c["checkExpectancyR"], reverse=True)
    lines += [
        "## 4. Best 10 cells by check-period expectancy (enough trades only)",
        "",
        "Treat these as leads, not results. Each pair tests 336 cells, so the best few will look good by chance.",
        "Check that the confidence interval stays above zero.",
        "",
        "| Strategy | Instrument | Cell | Choose trades | Check trades | Choose R | Check R | Check win % | Check 95% CI (R) |",
        "|---|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for c in flat[:10]:
        ci = c.get("checkCI95R")
        ci_text = f"{_fmt(ci[0])} to {_fmt(ci[1])}" if isinstance(ci, list) and len(ci) == 2 else "-"
        lines.append(
            f"| {c['strategy']} | {c['instrument']} | {c['cell']} | {c['chooseTrades']} | {c['checkTrades']} | "
            f"{_fmt(c['chooseExpectancyR'])} | {_fmt(c['checkExpectancyR'])} | {_fmt(c.get('checkWinRatePct'), 1)} | {ci_text} |"
        )
    if not flat:
        lines.append("| - | - | No cell had enough trades | - | - | - | - | - | - |")
    lines.append("")

    # 5. Condition plateaus
    lines += ["## 5. Conditions that earned their own plateau", ""]
    cond_rows = [
        (r["strategy"], r["instrument"], c)
        for r in complete
        for c in r.get("conditionPlateaus", [])
    ]
    if cond_rows:
        lines += [
            "| Strategy | Instrument | Dimension | Condition | Stop ACS | Target ACS | Check R |",
            "|---|---|---|---|---:|---:|---:|",
        ]
        for strategy, instrument, c in cond_rows[:40]:
            lines.append(
                f"| {strategy} | {instrument} | {c['dimension']} | {c['condition']} | "
                f"{c['stopFactor']} | {c['targetFactor']} | {_fmt(c['checkExpectancyR'])} |"
            )
        if len(cond_rows) > 40:
            lines.append(f"\n({len(cond_rows) - 40} more in acs_summary.json.)")
    else:
        lines.append("None. Every condition fell back to the pair level or to no recommendation.")
    lines.append("")

    # 6. Problems
    lines += ["## 6. Failed, timed-out or unreadable pairs", ""]
    if problems:
        lines += [
            "| File | Status | Elapsed s | Trades found | Reason |",
            "|---|---|---:|---:|---|",
        ]
        for r in problems:
            reason = str(r.get("reason") or "").replace("|", "/")[:160]
            lines.append(
                f"| {r['file']} | {r.get('status')} | {_fmt(r.get('elapsedSeconds'), 0)} | "
                f"{r.get('tradesFound') if r.get('tradesFound') is not None else '-'} | {reason} |"
            )
    else:
        lines.append("None.")
    lines.append("")
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Summarise ACS study partial results.")
    parser.add_argument("--partial-dir", type=Path, default=DEFAULT_PARTIAL_DIR)
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR)
    parser.add_argument("--min-choose", type=int, default=100)
    parser.add_argument("--min-check", type=int, default=30)
    parser.add_argument("--thin", type=int, default=150)
    args = parser.parse_args(argv)

    if not args.partial_dir.is_dir():
        print(f"Partial folder not found: {args.partial_dir}", file=sys.stderr)
        return 1
    if not list(args.partial_dir.glob("*.json")):
        print(f"No .json files in {args.partial_dir}", file=sys.stderr)
        return 1

    rows = load_all(args.partial_dir, args.min_choose, args.min_check)
    args.out_dir.mkdir(parents=True, exist_ok=True)
    md_path = args.out_dir / "acs_summary.md"
    json_path = args.out_dir / "acs_summary.json"
    md_path.write_text(build_markdown(rows, args), encoding="utf-8")
    json_path.write_text(json.dumps({"label": "Prototype - unverified", "pairs": rows}, indent=2), encoding="utf-8")

    complete = sum(1 for r in rows if r.get("status") == "complete")
    plateaus = sum(1 for r in rows if r.get("recommendation"))
    print(
        f"\nDone. {len(rows)} files, {complete} complete, {plateaus} with a plateau recommendation.\n"
        f"Wrote {md_path}\n      {json_path}",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
