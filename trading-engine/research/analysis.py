"""Plain-language analysis over finished backtests (Part 2 items 4, 7 and 8)."""

import math
from collections import defaultdict
from datetime import datetime
from typing import Dict, Iterable, List, Optional, Sequence


def _number(value, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _profit_factor(rs: Sequence[float]) -> Optional[float]:
    gains = sum(value for value in rs if value > 0)
    losses = abs(sum(value for value in rs if value < 0))
    if losses == 0:
        return 9.99 if gains > 0 else None
    return gains / losses


def _trade_r(trade: dict) -> float:
    for key in ("rMultiple", "r_multiple", "R"):
        if key in trade and trade[key] is not None:
            return _number(trade[key])
    return 0.0


def _trade_time(trade: dict) -> Optional[datetime]:
    for key in ("openedAt", "entryTime", "entry_time", "signalTime"):
        value = trade.get(key)
        if value:
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            except ValueError:
                continue
    return None


def summarise_result(result: dict) -> dict:
    """One row for the sortable results table."""
    overview = result.get("overview") or {}
    config = result.get("config") or {}
    trades = result.get("trades") or []
    r_values = [_trade_r(trade) for trade in trades]
    bloomberg_pf = overview.get("profitFactor")
    if bloomberg_pf is None:
        bloomberg_pf = _profit_factor(r_values)
    gross_gains = sum(_number(t.get("grossPnl")) for t in trades if _number(t.get("grossPnl")) > 0)
    gross_losses = abs(sum(_number(t.get("grossPnl")) for t in trades if _number(t.get("grossPnl")) < 0))
    gross_pf = gross_gains / gross_losses if gross_losses else (9.99 if gross_gains else None)
    return {
        "id": result.get("id"),
        "strategy": config.get("strategyId") or result.get("strategyName"),
        "variant": config.get("variant"),
        "pair": (config.get("pairs") or [None])[0],
        "timeframe": config.get("timeframe"),
        "trades": int(overview.get("totalTrades") or len(trades)),
        "winRate": _number(overview.get("winRate")),
        "profitFactor": None if bloomberg_pf is None else round(_number(bloomberg_pf), 3),
        "grossProfitFactor": None if gross_pf is None else round(gross_pf, 3),
        "expectancyR": round(
            _number(overview.get("expectancyR"))
            if overview.get("expectancyR") is not None
            else (sum(r_values) / len(r_values) if r_values else 0.0),
            4,
        ),
        "maxDrawdownPercent": _number(overview.get("maxDrawdownPercent")),
        "tooFewTrades": int(overview.get("totalTrades") or len(trades)) < 100,
        "parameters": config.get("parameters") or {},
        "createdAt": result.get("createdAt"),
    }


def _period_key(moment: datetime, period: str) -> str:
    if period == "half_year":
        half = "H1" if moment.month <= 6 else "H2"
        return f"{moment.year}-{half}"
    quarter = (moment.month - 1) // 3 + 1
    return f"{moment.year}-Q{quarter}"


def extract_period_rows(
    trades: Iterable[dict],
    period: str = "half_year",
) -> List[dict]:
    """Profit factor and trade count per quarter or half-year."""
    if period not in ("quarter", "half_year"):
        raise ValueError("period must be 'quarter' or 'half_year'.")
    grouped: Dict[str, List[float]] = defaultdict(list)
    for trade in trades:
        moment = _trade_time(trade)
        if moment is None:
            continue
        grouped[_period_key(moment, period)].append(_trade_r(trade))
    rows = []
    for key in sorted(grouped):
        values = grouped[key]
        rows.append(
            {
                "period": key,
                "trades": len(values),
                "winRate": round(sum(value > 0 for value in values) / len(values) * 100, 1),
                "profitFactor": (
                    None if _profit_factor(values) is None else round(_profit_factor(values), 3)
                ),
                "netR": round(sum(values), 4),
            }
        )
    return rows


def pair_verdict(summary: dict, periods: Optional[List[dict]] = None) -> dict:
    """Plain-label verdict for one strategy/pair, never a promise of profit."""
    trades = int(summary.get("trades") or 0)
    pf = summary.get("profitFactor")
    gross_pf = summary.get("grossProfitFactor")
    periods = periods or []
    if trades < 100:
        return {
            "label": "not_enough_trades",
            "plainLabel": "Not enough trades",
            "reasons": [f"Only {trades} trades; 100 are needed before judging."],
        }
    if pf is None or _number(pf) < 1.0:
        if gross_pf is not None and _number(gross_pf) >= 1.2 and _number(pf) < 1.0:
            return {
                "label": "costs",
                "plainLabel": "Falls apart on costs",
                "reasons": [
                    f"Gross profit factor {_number(gross_pf):.2f} but after costs {_number(pf):.2f}."
                ],
            }
        return {
            "label": "not_profitable",
            "plainLabel": "Does not make money",
            "reasons": [f"Profit factor is {pf}; below 1.0."],
        }
    usable = [row for row in periods if int(row.get("trades") or 0) >= 10]
    positive = [row for row in usable if _number(row.get("profitFactor"), 0) > 1.0]
    if len(usable) >= 2 and len(positive) == 1:
        return {
            "label": "one_lucky_period",
            "plainLabel": "Only one lucky period",
            "reasons": [
                f"Only {positive[0]['period']} was positive; the other periods were not."
            ],
        }
    if len(usable) >= 2 and len(positive) < len(usable):
        return {
            "label": "inconsistent",
            "plainLabel": "Inconsistent between periods",
            "reasons": [
                f"{len(positive)} of {len(usable)} periods were positive."
            ],
        }
    return {
        "label": "looks_real",
        "plainLabel": "Looks real (still unverified)",
        "reasons": [
            f"{trades} trades, profit factor {_number(pf):.2f}"
            + (f", positive in all {len(usable)} judged periods." if usable else ".")
        ],
    }


def settings_heatmap(runs: Iterable[dict], minimum_runs: int = 1) -> dict:
    """Profit factor per setting value, as rows ready for a colour grid."""
    cells: Dict[str, Dict[str, List[float]]] = defaultdict(lambda: defaultdict(list))
    for run in runs:
        parameters = run.get("parameters") or (run.get("config") or {}).get("parameters") or {}
        summary = run if "profitFactor" in run else summarise_result(run)
        pf = summary.get("profitFactor")
        if pf is None or int(summary.get("trades") or 0) == 0:
            continue
        for key, value in parameters.items():
            if isinstance(value, (list, tuple, dict)):
                continue
            cells[str(key)][str(value)].append(_number(pf))
    rows = []
    for setting in sorted(cells):
        values = cells[setting]
        rows.append(
            {
                "setting": setting,
                "values": [
                    {
                        "value": value,
                        "runs": len(scores),
                        "averageProfitFactor": round(sum(scores) / len(scores), 3),
                    }
                    for value, scores in sorted(values.items())
                    if len(scores) >= minimum_runs
                ],
            }
        )
    return {"settings": rows}
