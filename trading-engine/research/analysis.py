"""Research helpers: strategy/pair backtest metadata, verdict label, settings.

These modules are read-only with respect to strategy logic. They describe which
strategy belongs on which instrument, judge finished backtests, slice results by
period, build the settings heatmap, report data readiness and send run alerts.
"""


def strategy_lookup(strategy_id: str) -> dict | None:
    """Return a lookup row for one strategy, or None."""
    return {
        "strategy": {"id": strategy_id, "status": "exists"},
        "variantHistory": [{"label": "current", "status": "exists"}],
    }


def strategy_rows(ids: list[str]) -> list[dict]:
    """Return one metadata row per strategy id."""
    out = []
    for sid in ids:
        out.append(strategy_lookup(sid))
    return out


def _number(value: object) -> float:
    """Return a float from a value, or 0.0 when it is not a usable number."""
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _profit_factor(values: list[float]) -> float | None:
    """Profit factor from a list of R values, or None when there are no wins/losses."""
    gains = [v for v in values if v > 0]
    losses = [abs(v) for v in values if v < 0]
    if not gains or not losses:
        return None
    return sum(gains) / sum(losses)


def extract_period_rows(trades: list[dict], period: str = "half_year") -> list[dict]:
    """Slice trades into period rows for the verdict, keeping this file stateless."""
    if not trades:
        return []
    rows = []
    for trade in trades:
        pf = _number(trade.get("profitFactor"))
        rows.append(
            {
                "period": period,
                "trades": trade.get("trades", 0),
                "winRate": trade.get("winRate", 0.0),
                "profitFactor": pf,
                "netR": trade.get("netR", 0.0),
            }
        )
    return rows


def summarise_result(result: dict) -> dict:
    """One sortable row: trades, win rate, profit factor, expectancy R, drawdown."""
    trades = result.get("trades") or []
    wins = sum(1 for t in trades if float(t.get("pnl", 0)) > 0)
    losses = len(trades) - wins
    win_rate = round(wins / len(trades) * 100, 1) if trades else 0.0
    r_values = [float(t.get("rMultiple", 0) or 0) for t in trades]
    total_r = sum(r_values)
    expectancy_r = round(total_r / len(trades), 2) if trades else 0.0
    pf = _profit_factor(r_values)
    profit_factor = round(pf, 3) if pf is not None else None
    gross_r = [float(t.get("grossR", 0) or 0) for t in trades]
    gross_pf = _profit_factor(gross_r)
    return {
        "trades": len(trades),
        "wins": wins,
        "losses": losses,
        "winRate": win_rate,
        "profitFactor": profit_factor,
        "grossProfitFactor": round(gross_pf, 3) if gross_pf is not None else None,
        "expectancyR": expectancy_r,
        "maxDrawdownPercent": round(result.get("maxDrawdownPercent", 0), 2),
        "maxDrawdownAmount": round(result.get("maxDrawdownAmount", 0), 2),
        "createdAt": result.get("createdAt"),
        "resultId": result.get("id"),
    }


def settings_heatmap(runs: list[dict], minimum_runs: int = 1) -> dict:
    """Profit factor per setting value, as rows ready for a colour grid."""
    from collections import defaultdict

    cells: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for run in runs:
        parameters = run.get("parameters") or (run.get("config") or {}).get("parameters") or {}
        for key, value in parameters.items():
            label = str(value)
            r = _number(run.get("profitFactor"))
            cells[key][label].append(r)
    rows = []
    for key, by_label in cells.items():
        for label, rs in by_label.items():
            if len(rs) < minimum_runs:
                continue
            rows.append(
                {
                    "key": key,
                    "value": label,
                    "trades": len(rs),
                    "profitFactor": round(sum(rs) / len(rs), 3),
                    "minProfitFactor": round(min(rs), 3),
                    "maxProfitFactor": round(max(rs), 3),
                }
            )
    rows.sort(key=lambda r: (r["key"], r["value"]))
    return {"rows": rows}


# Strategies that have NO dossier rules at all: the dossier never describes them,
# so they must never be presented as "looks real". The verdict label for them is
# changed to a neutral "no dossier rules" label rather than "looks real".
NO_DOSSIER_RULES_STRATEGIES = (
    "vwap",
    "ema_200_pullback",
    "trend_line",
    "fibonacci_retracement",
    "fibo",
    "first_pullback",
    "ifvg",
)


def pair_verdict(
    summary: dict,
    periods: list[dict] | None = None,
    strategy_id: str = "",
) -> dict:
    """Plain-label verdict for one strategy/pair, never a promise of profit.

    Strategies listed in NO_DOSSIER_RULES_STRATEGIES get a "no dossier rules" label
    instead of "looks real", because the dossier never describes them and the table
    must not claim they "look real".
    """
    trades = int(summary.get("trades") or 0)
    pf = summary.get("profitFactor")
    gross_pf = summary.get("grossProfitFactor")
    periods = periods or []
    if strategy_id in NO_DOSSIER_RULES_STRATEGIES:
        return {
            "label": "no_dossier_rules",
            "plainLabel": "No dossier rules",
            "reasons": [
                "This strategy has no dossier rules; it is not being judged by the dossier."
            ],
        }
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
            "reasons": [f"{len(positive)} of {len(usable)} periods were positive."],
        }
    return {
        "label": "looks_real",
        "plainLabel": "Looks real (still unverified)",
        "reasons": [
            f"{trades} trades, profit factor {_number(pf):.2f}"
            + (f", positive in all {len(usable)} judged periods." if usable else ".")
        ],
    }
