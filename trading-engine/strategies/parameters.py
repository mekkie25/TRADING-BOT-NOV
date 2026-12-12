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
from textwrap import dedent
from typing import Dict, List, Optional

# Chosen with the variant picker on the screen, not as a setting.
SKIPPED_KEYS = {"variant"}

# Settings that only accept a fixed set of words (see strategies/common.py).
CHOICES: Dict[str, List[str]] = {
    "sl_mode": ["volatility_scaled", "fixed", "structural", "adr"],
    "tp_mode": ["volatility_scaled", "fixed", "structural", "adr"],
    # Empty means "use the strategy's own default"; these names never get
    # confused with a setting key during coercion.
    "stop_preset": [
        "", "gold_30", "gold_40", "gold_50", "gold_100",
        "us30_40", "us30_60", "indices_30",
        "nas_power_ranger_50", "oes_52",
    ],
    "opening_session": ["Asia", "London", "New York"],
    "range_minutes": ["5", "15", "60"],
    "dossier_rules": ["on", "off"],
    "entry_model": ["classic", "dossier"],
    "be_rule": ["none", "80pct_of_target", "at_1R", "close_beyond_pivot", "after_partial"],
    "vwap_anchor": ["daily_open", "session_open", "london"],
    "flip_stop": ["swing", "both_lines"],
    "asia_window": ["01:00-06:00", "00:00-05:00"],
    "eq_reference": ["previous_day", "asia"],
    "breakout_target": ["nearest", "r1_s1", "r2_s2", "prior_extreme", "adr"],
    "orb_stop": ["supertrend", "opposite_edge"],
    "volume_profile_window": ["session", "day"],
}

# One-line help shown next to a setting.
HINTS: Dict[str, str] = {
    "sl_mode": "Used in Strategy stop/target mode; ATR(14) comparison overrides this.",
    "tp_mode": "Used in Strategy stop/target mode; ATR(14) comparison overrides this.",
    "sl_multiple": "Used for volatility-scaled strategy stops (ACS multiple) and as the ATR(14) comparison multiple.",
    "tp_multiple": "Used for volatility-scaled strategy targets (ACS multiple) and as the ATR(14) comparison multiple.",
    "fixed_stop": "Used when sl_mode is fixed; distance uses the configured instrument unit.",
    "fixed_target": "Used when tp_mode is fixed; distance uses the configured instrument unit.",
    "structural_buffer_acs": "Added around a structural stop when the strategy specifies one.",
    "stop_preset": "Named stop where sources disagree (gold 30/40/50/100, US30 40/60, indices 30, NAS 50, OES 52). Empty uses the strategy default.",
    "opening_session": "Which session's opening range to use; empty follows the active session and then New York off-session.",
    "volume_profile_window": "session = the old short window; day = the whole UTC day (fixes the empty profile outside sessions).",
    "range_minutes": (
        "Power Ranger / Intra-Range opening range length in minutes. The dossier names "
        "5, 15 and 60 but does not pin one; this is 'not stated in the dossier'."
    ),
    "dossier_rules": (
        "On means the strategy uses the dossier's defaults where they exist "
        "(Power Ranger NAS100 two-candle confirmation, Intra-Range 30-pip default stop)."
    ),
    "be_rule": "Move the stop to the entry price after the selected trigger. The default is off.",
    "pivot_high_volatility_only": "Confirmed first pivot variant. Require the 75th to below the 95th percentile of recent candle ranges.",
    "pivot_last_entry_day": "Confirmed first pivot variant. Last entry day of the Johannesburg calendar month (31 allows every day).",
    "pivot_stop_acs_days": "Confirmed first pivot variant. Active UTC dates for a range stop. 0 uses the recent-candle average.",
    "eq_retrace_exit": "Reserved for a future EQ retracement exit experiment. Default off.",
    "entry_model": (
        "Grabber entry rule. 'classic' = screen's default (EQ hold / confirmation). "
        "'dossier' = dossier's reclaim/EQ-close entry and the dossier target ladder; "
        "stop_preset and fixed_stop really apply in dossier mode."
    ),
    "stop_preset": (
        "Named stop where sources disagree (gold 30/40/50/100, US30 40/60, indices 30, "
        "NAS 50, OES 52). Empty uses the strategy default. In dossier mode the default "
        "stop is 30 pips and these presets apply."
    ),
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
    tree = ast.parse(dedent(source))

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
    from strategies.registry import STRATEGY_MODULES, TWO_GS_ASIA_STRATEGIES, TWO_GS_STRATEGIES

    if strategy_id not in STRATEGY_MODULES:
        return []
    if strategy_id in TWO_GS_ASIA_STRATEGIES:
        from strategies.two_gs_asia import asia_signal, completed_sweeps, opening_groups, replay

        module = importlib.import_module(STRATEGY_MODULES[strategy_id])
        functions = (module.evaluate_2gs, replay, opening_groups, completed_sweeps, asia_signal)
        own = {}
        for function in functions:
            for key, default in settings_from_source(inspect.getsource(function)).items():
                own.setdefault(key, default)
        own["sl_mode"] = "fixed"
        own["tp_mode"] = "structural"
        if strategy_id in ("two_gs_first_five_fade", "two_gs_intra_range", "two_gs_grids"):
            own["sl_mode"] = "structural"
        if strategy_id in ("two_gs_first_five_fade", "two_gs_power_ranger"):
            own["tp_mode"] = "risk_multiple"
        own["target_r"] = {"two_gs_power_ranger": 3.0, "two_gs_first_five_fade": 1.0}.get(strategy_id, 2.0)
        if strategy_id == "two_gs_power_ranger":
            own["be_rule"] = "half_target"
        if strategy_id == "two_gs_513":
            own["sl_mode"] = "adr"
            own["be_rule"] = "80pct_of_target"
    elif strategy_id in ("the_ride", "the_rubber_band", "two_gs_pre_market_orb", "two_gs_pivot_retest", "two_gs_first_pullback"):
        from strategies.the_flip import market_lines, playbook_inputs
        from strategies.two_gs_asia import asia_signal

        module = importlib.import_module(STRATEGY_MODULES[strategy_id])
        if strategy_id == "two_gs_pre_market_orb":
            source = inspect.getsource(module.PreMarketOrb.prepare)
        elif strategy_id == "two_gs_first_pullback":
            source = inspect.getsource(module.prepare_replay_2gs)
        else:
            source = inspect.getsource(module)
        own = settings_from_source(source)
        for function in (market_lines, playbook_inputs, asia_signal):
            for key, default in settings_from_source(inspect.getsource(function)).items():
                own.setdefault(key, default)
        own["sl_mode"] = "structural"
        own["tp_mode"] = "open" if strategy_id in ("the_ride", "two_gs_pre_market_orb") else "structural"
        if strategy_id == "two_gs_pre_market_orb":
            own["orb_fixed_stop"] = 80.0
    else:
        own = settings_from_source(_source_of(STRATEGY_MODULES[strategy_id]))
    if strategy_id in TWO_GS_STRATEGIES:
        own["max_session_loss_R"] = 2.0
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
                choices = CHOICES[key]
                if (strategy_id in TWO_GS_ASIA_STRATEGIES or strategy_id == "two_gs_pivot_retest") and key == "tp_mode":
                    choices = [*choices, "risk_multiple"]
                elif strategy_id in ("the_ride", "two_gs_pre_market_orb") and key == "tp_mode":
                    choices = [*choices, "open"]
                    if strategy_id == "two_gs_pre_market_orb":
                        choices.append("risk_multiple")
                elif strategy_id == "two_gs_power_ranger" and key == "be_rule":
                    choices = [*choices, "half_target"]
                elif strategy_id not in TWO_GS_STRATEGIES:
                    choices = [choice for choice in choices if choice not in ("adr", "after_partial")]
                row["choices"] = choices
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
        if not isinstance(value, str):
            raise ValueError(f"'{key}' must be a word.")
        if not value.strip() and key == "stop_preset":
            return ""
        if not value.strip():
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
    """Check the settings a person typed. Unknown names and wrong kinds are refused.

    Shared settings from strategies/common.py are accepted even when the
    strategy's own source did not list them, because every strategy reads them
    through the shared helper. Missing shared keys are still refused.
    """
    if not raw:
        return {}
    from strategies.shared_settings import shared_setting_rows_for

    own = {row["key"]: row for row in settings_for(strategy_id)}
    shared_rows = shared_setting_rows_for(strategy_id)
    known = {**own, **shared_rows}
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
