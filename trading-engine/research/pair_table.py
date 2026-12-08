"""Editable table of which instruments each strategy is designed for.

The file lives in data/strategy_pair_table.json so it can be edited on disk
without touching code. "any" means the strategy is intended to run on every
backtest instrument (Grabber is the dossier's example).
"""

import json
from pathlib import Path
from typing import Dict, List, Optional

from strategies.registry import STRATEGY_MODULES

TABLE_PATH = Path(__file__).resolve().parent.parent / "data" / "strategy_pair_table.json"

# Strategy -> designed instruments. Anything not listed uses DEFAULT_PAIRS.
DEFAULT_PAIR_TABLE: Dict[str, List[str]] = {
    "grabber": ["XAUUSD", "US30", "NAS100", "DAX"],
    "power_ranger": ["NAS100", "XAUUSD", "US30", "DAX"],
    "intra_range": ["XAUUSD", "US30", "NAS100", "DAX"],
    "orb": ["XAUUSD", "US30", "NAS100", "DAX"],
    "orb_value_reversal": ["XAUUSD", "US30", "NAS100", "DAX"],
    "value_area": ["XAUUSD", "US30", "NAS100", "DAX"],
    "vwap": ["XAUUSD", "US30", "NAS100", "DAX"],
    "five_thirteen": ["NAS100", "DAX", "BTCUSD"],
    "grids": ["XAUUSD"],
    "oes": ["XAUUSD"],
    "asia_breakout": ["XAUUSD", "US30", "NAS100"],
    "asia_fade": ["XAUUSD", "US30"],
    "cracker": ["US30", "NAS100"],
    "reversal": ["XAUUSD", "US30", "NAS100", "DAX"],
    "first_pullback": ["XAUUSD"],
    "ema_200_pullback": ["XAUUSD", "US30", "NAS100", "DAX"],
    "ifvg": ["XAUUSD", "NAS100"],
    "all_time_high": ["XAUUSD", "US30", "NAS100", "DAX"],
    "pdh_pdl_reversal": ["XAUUSD", "US30", "NAS100", "DAX"],
    "session_low_reversal": ["XAUUSD", "NAS100", "DAX"],
}

# STRATEGY_DOSSIER_PASS2 never gives EURUSD, GBPUSD or USDJPY a strategy. The
# table below lists only the pairs the dossier names with a quote for each
# strategy (restricted to XAUUSD, US30, NAS100, DAX, plus BTCUSD for 513).
# A saved data/strategy_pair_table.json overrides these on purpose (it is the
# editable table), so delete that file if it still holds the old forex pairs.
DEFAULT_PAIRS = ["XAUUSD", "US30", "NAS100", "DAX"]
RETIRED_STRATEGIES = {"cracker"}


def _clean(table: Dict[str, object]) -> Dict[str, List[str]]:
    cleaned: Dict[str, List[str]] = {}
    for strategy, pairs in table.items():
        if not isinstance(strategy, str) or not isinstance(pairs, list):
            continue
        values = [str(pair).strip().upper() for pair in pairs if str(pair).strip()]
        if values:
            cleaned[strategy] = values
    return cleaned


def load_pair_table(path: Optional[Path] = None) -> Dict[str, List[str]]:
    target = Path(path) if path is not None else TABLE_PATH
    if not target.exists():
        return dict(DEFAULT_PAIR_TABLE)
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return dict(DEFAULT_PAIR_TABLE)
    if not isinstance(raw, dict):
        return dict(DEFAULT_PAIR_TABLE)
    merged = dict(DEFAULT_PAIR_TABLE)
    merged.update(_clean(raw))
    return merged


def save_pair_table(table: Dict[str, object], path: Optional[Path] = None) -> Dict[str, List[str]]:
    cleaned = _clean(table)
    target = Path(path) if path is not None else TABLE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cleaned, indent=2) + "\n", encoding="utf-8")
    return cleaned


def strategies_for_mode(mode: str, table: Optional[Dict[str, List[str]]] = None) -> List[str]:
    """Strategy ids for "designed" mode. "all" mode uses every registered strategy."""
    if mode == "all":
        return list(STRATEGY_MODULES)
    return [strategy for strategy in STRATEGY_MODULES if strategy not in RETIRED_STRATEGIES]


def pairs_for_strategy(
    strategy: str,
    table: Optional[Dict[str, List[str]]] = None,
    instruments: Optional[List[str]] = None,
) -> List[str]:
    available = list(instruments or DEFAULT_PAIRS)
    mapping = table or load_pair_table()
    pairs = mapping.get(strategy, DEFAULT_PAIRS)
    if any(pair.lower() == "any" for pair in pairs):
        return available
    return [pair for pair in available if pair in pairs]
