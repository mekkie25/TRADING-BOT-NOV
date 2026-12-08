"""Shared settings are accepted even when a strategy's own source did not list them.

Every strategy reads the shared exit settings (sl_mode, tp_mode, volume_profile_window,
etc.) through the shared helper, even though the strategy source itself may not call
settings.get("volume_profile_window", ...) directly. This small helper module exists so
the settings screen, parameter coercion, and clean_parameters can treat those shared names
as valid for any registered strategy without changing any strategy's logic.

Read-only with respect to strategy logic.
"""

from __future__ import annotations

from typing import Dict, List, Optional

import ast
import importlib
import inspect
import math

from strategies.parameters import CHOICES, HINTS, _kind, settings_from_source, _source_of, settings_for


def shared_setting_rows_for(strategy_id: str) -> Dict[str, dict]:
    """Return one row per shared setting that is valid for this strategy (key -> row).

    The row shape mirrors the one built by strategies.parameters.settings_for, so the
    rest of the screen / coercion code can reuse it verbatim.
    """
    own = {row["key"]: row for row in settings_for(strategy_id)}
    shared = settings_from_source(_source_of("strategies.common"))
    rows: Dict[str, dict] = {}
    for key, default in shared.items():
        if key in own:
            continue
        rows[key] = {
            "key": key,
            "type": _kind(default),
            "default": default,
            "group": "shared",
            "choices": CHOICES.get(key),
            "hint": HINTS.get(key),
        }
    return rows
