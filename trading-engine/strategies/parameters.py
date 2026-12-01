"""The settings a strategy reads, so the screen can list them and a run can change them.

Every strategy's evaluate() reads its tunable settings with `settings.get("name", default)`.
This module reads the strategy file, plus strategies/common.py (shared by every strategy for
stops, targets and confluence), and lists each setting whose default is a plain value.

It never changes a strategy's logic. It only reports what the strategy already accepts and
checks the values a person typed before a run starts, so a typo cannot silently turn into
a different test.

Settings whose default is worked out in code (not a plain value) are not listed.
"""

import ast
import importlib
import inspect
import math
from typing import Dict, List, Optional

# Chosen with the variant picker on the screen, not as a setting.
SKIPPED_KEYS = {"variant"}

# Settings that only accept a fixed set of words (see strategies/common.py).
CHOICES: Dict[str, List[str]] = {
    "sl_mode": ["volatility_scaled", "fixed", "structural"],
    "tp_mode": ["volatility_scaled", "fixed", "structural"],
}

# One-line help shown next to a setting.
# The backtester's simulator always sets the stop and target as sl_multiple / tp_multiple times its own
# ATR(14). It ignores sl_mode, tp_mode, fixed_stop, fixed_target and structural stops (engine/simulator.py),
# so the hints say so rather than letting a change look like it did something.
HINTS: Dict[str, str] = {
    "sl_mode": "NOT USED by the backtester yet: stops are always sl_multiple x ATR(14), whatever this says.",
    "tp_mode": "NOT USED by the backtester yet: targets are always tp_multiple x ATR(14), whatever this says.",
    "sl_multiple": "Stop distance = this x ATR(14). The backtester uses this.",
    "tp_multiple": "Target distance = this x ATR(14). The backtester uses this.",
    "fixed_stop": "NOT USED by the backtester yet (see sl_mode).",
    "fixed_target": "NOT USED by the backtester yet (see tp_mode).",
    "structural_buffer_acs": "NOT USED by the backtester yet: structural stops are ignored.",
}


def _kind(value: object) -> Optional[str]:
    """The kind of a plain default value, or None when it cannot be edited on the screen."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number" if math.isfinite(value) else None
    if isinstance(value, str):
        return "text"
    if isinstance(value, (tuple, list)) and value and all(isinstance(item, str) for item in value):
        return "list"
    return None


def settings_from_source(source: str) -> Dict[str, object]:
    """{setting name: default} for every `x.get("name", plain default)` where x holds the parameters."""
    tree = ast.parse(source)

    # Names that hold the parameters: `parameters` itself and anything built from it,
    # for example `settings = parameters or {}` or `settings = dict(parameters or {})`.
    holders = {"parameters"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(inner, ast.Name) and inner.id == "parameters"
            for inner in ast.walk(node.value)
        ):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    holders.add(target.id)

    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)]
    calls.sort(key=lambda node: (node.lineno, node.col_offset))

    found: Dict[str, object] = {}
    for call in calls:
        function = call.func
        if not (
            isinstance(function, ast.Attribute)
            and function.attr == "get"
            and isinstance(function.value, ast.Name)
            and function.value.id in holders
        ):
            continue
        if len(call.args) != 2:
            continue
        first = call.args[0]
        if not (isinstance(first, ast.Constant) and isinstance(first.value, str)):
            continue
        key = first.value
        if key in SKIPPED_KEYS or key in found:
            continue
        try:
            default = ast.literal_eval(call.args[1])
        except (ValueError, SyntaxError):
            continue
        if _kind(default) is None:
            continue
        found[key] = default
    return found


def _source_of(module_name: str) -> str:
    return inspect.getsource(importlib.import_module(module_name))


def settings_for(strategy_id: str) -> List[Dict[str, object]]:
    """The editable settings of one strategy: its own first, then the shared exit settings."""
    from strategies.registry import STRATEGY_MODULES

    if strategy_id not in STRATEGY_MODULES:
        return []
    own = settings_from_source(_source_of(STRATEGY_MODULES[strategy_id]))
    shared = {
        key: value
        for key, value in settings_from_source(_source_of("strategies.common")).items()
        if key not in own
    }

    rows: List[Dict[str, object]] = []
    for group, values in (("strategy", own), ("shared", shared)):
        for key, default in values.items():
            row: Dict[str, object] = {
                "key": key,
                "type": _kind(default),
                "default": list(default) if isinstance(default, (tuple, list)) else default,
                "group": group,
            }
            if key in CHOICES:
                row["choices"] = CHOICES[key]
            if key in HINTS:
                row["hint"] = HINTS[key]
            rows.append(row)
    return rows


def _coerce(key: str, row: Dict[str, object], value: object) -> object:
    kind = row["type"]
    if kind == "boolean":
        if not isinstance(value, bool):
            raise ValueError(f"'{key}' must be on or off.")
        return value
    if kind == "integer":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"'{key}' must be a whole number.")
        if isinstance(value, float) and (not math.isfinite(value) or not value.is_integer()):
            raise ValueError(f"'{key}' must be a whole number.")
        return int(value)
    if kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"'{key}' must be a number.")
        return float(value)
    if kind == "text":
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"'{key}' must be a word, not empty.")
        text = value.strip()
        choices = row.get("choices")
        if choices and text not in choices:
            raise ValueError(f"'{key}' must be one of: {', '.join(choices)}.")  # type: ignore[arg-type]
        return text
    if kind == "list":
        items = value.split(",") if isinstance(value, str) else value
        if not isinstance(items, (list, tuple)) or not all(isinstance(item, str) for item in items):
            raise ValueError(f"'{key}' must be a list of words separated by commas.")
        cleaned = [item.strip() for item in items if item.strip()]
        if not cleaned:
            raise ValueError(f"'{key}' needs at least one value.")
        return cleaned
    raise ValueError(f"'{key}' cannot be changed.")


def clean_parameters(strategy_id: str, raw: Optional[Dict[str, object]]) -> Dict[str, object]:
    """Check the settings a person typed. Unknown names and wrong kinds are refused."""
    if not raw:
        return {}
    known = {row["key"]: row for row in settings_for(strategy_id)}
    cleaned: Dict[str, object] = {}
    for key, value in raw.items():
        row = known.get(key)
        if row is None:
            raise ValueError(f"'{key}' is not a setting of {strategy_id}.")
        cleaned[key] = _coerce(key, row, value)
    return cleaned


def describe_changes(changed: Dict[str, object]) -> str:
    """Short text like 'fixed_stop=20, sl_mode=fixed' for run names and the comparison table."""
    parts = []
    for key, value in changed.items():
        shown = "/".join(value) if isinstance(value, list) else value
        parts.append(f"{key}={shown}")
    return ", ".join(parts)
