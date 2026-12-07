"""Named stop presets for the values where the sources disagree (dossier + master file).

The audit/dossier lists gold 30/40/50/100 pips, US30 40/60, indices 30,
NAS100 Power Ranger 50 and OES 52. None of these is chosen for you: a strategy
uses the value in ``fixed_stop`` unless the caller names a preset here.

A strategy setting ``stop_preset`` is a plain word. When it is empty, the
strategy keeps its own default. When it names a preset, that preset's stop is
used for the matching instrument, in the instrument's own pip/point unit.
"""

from typing import Dict, Optional

# name -> (instrument or None for any, stop distance, unit, description)
STOP_PRESETS: Dict[str, tuple] = {
    "gold_30": ("XAUUSD", 30.0, "pips", "Gold 30 pips"),
    "gold_40": ("XAUUSD", 40.0, "pips", "Gold 40 pips"),
    "gold_50": ("XAUUSD", 50.0, "pips", "Gold 50 pips"),
    "gold_100": ("XAUUSD", 100.0, "pips", "Gold 100 pips"),
    "us30_40": ("US30", 40.0, "points", "US30 40 points"),
    "us30_60": ("US30", 60.0, "points", "US30 60 points"),
    "indices_30": (None, 30.0, "points", "Indices 30 points"),
    "nas_power_ranger_50": ("NAS100", 50.0, "points", "NAS100 Power Ranger 50 points"),
    "oes_52": (None, 52.0, "pips", "OES 52 pips"),
}


def preset_stop(symbol: str, name: object) -> Optional[float]:
    """Stop distance for a named preset, or None when the name is empty/mismatched."""
    if name is None or str(name).strip() == "":
        return None
    key = str(name).strip().lower()
    preset = STOP_PRESETS.get(key)
    if preset is None:
        raise ValueError(
            "stop_preset must be one of: " + ", ".join(sorted(STOP_PRESETS)) + "."
        )
    instrument, distance, _unit, _description = preset
    if instrument is not None and str(symbol).upper() != instrument:
        return None
    return float(distance)


def preset_unit(name: object, fallback: str) -> str:
    preset = STOP_PRESETS.get(str(name).strip().lower()) if name else None
    return preset[2] if preset else fallback
