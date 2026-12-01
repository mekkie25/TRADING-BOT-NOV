"""Tests for finding, checking and passing on changed strategy settings."""

import json
import tempfile
import unittest
from pathlib import Path

from strategies.parameters import (
    clean_parameters,
    describe_changes,
    settings_for,
    settings_from_source,
)
from strategies.registry import STRATEGY_MODULES


SAMPLE_SOURCE = '''
def evaluate(candles, facts, spec, parameters=None, variant="a"):
    settings = parameters or {}
    chosen = str(settings.get("variant", variant))
    minimum = int(settings.get("minimum_candles", 2))
    sessions = settings.get("allowed_sessions", ("London", "New York"))
    stop = float(settings.get("fixed_stop", 30.0))
    unit = settings.get("distance_unit", "points" if spec else "pips")
    worked_out = settings.get("worked_out", default_stop)
    nothing = settings.get("no_default")
    other = unrelated.get("not_a_setting", 5)
'''


class ReadingSettingsTests(unittest.TestCase):
    def test_plain_defaults_are_found_in_order(self):
        found = settings_from_source(SAMPLE_SOURCE)
        self.assertEqual(
            list(found), ["minimum_candles", "allowed_sessions", "fixed_stop"]
        )
        self.assertEqual(found["fixed_stop"], 30.0)

    def test_variant_and_worked_out_defaults_are_left_out(self):
        found = settings_from_source(SAMPLE_SOURCE)
        for left_out in ("variant", "distance_unit", "worked_out", "no_default", "not_a_setting"):
            self.assertNotIn(left_out, found)

    def test_asia_fade_lists_its_own_and_the_shared_settings(self):
        rows = {row["key"]: row for row in settings_for("asia_fade")}
        self.assertEqual(rows["fixed_stop"]["default"], 30.0)
        self.assertEqual(rows["fixed_stop"]["group"], "strategy")
        self.assertEqual(rows["sl_mode"]["default"], "volatility_scaled")
        self.assertEqual(rows["sl_mode"]["group"], "shared")
        self.assertEqual(rows["allowed_sessions"]["type"], "list")
        self.assertNotIn("variant", rows)

    def test_every_strategy_can_be_listed(self):
        for strategy_id in STRATEGY_MODULES:
            with self.subTest(strategy=strategy_id):
                rows = settings_for(strategy_id)
                self.assertIsInstance(rows, list)
                self.assertTrue(any(row["key"] == "sl_mode" for row in rows))

    def test_unknown_strategy_has_no_settings(self):
        self.assertEqual(settings_for("validation_trivial"), [])


class CheckingSettingsTests(unittest.TestCase):
    def test_good_values_are_accepted_and_tidied(self):
        cleaned = clean_parameters(
            "asia_fade",
            {
                "fixed_stop": 20,
                "sl_mode": " fixed ",
                "allowed_sessions": "London, New York",
                "require_solid_body": True,
                "minimum_candles": 3.0,
            },
        )
        self.assertEqual(cleaned["fixed_stop"], 20.0)
        self.assertEqual(cleaned["sl_mode"], "fixed")
        self.assertEqual(cleaned["allowed_sessions"], ["London", "New York"])
        self.assertIs(cleaned["require_solid_body"], True)
        self.assertEqual(cleaned["minimum_candles"], 3)

    def test_nothing_changed_gives_nothing(self):
        self.assertEqual(clean_parameters("asia_fade", {}), {})
        self.assertEqual(clean_parameters("asia_fade", None), {})

    def test_typos_and_wrong_kinds_are_refused(self):
        bad_values = [
            {"fixd_stop": 20},
            {"sl_mode": "fixd"},
            {"fixed_stop": "abc"},
            {"fixed_stop": float("nan")},
            {"minimum_candles": 2.5},
            {"require_solid_body": "yes"},
            {"allowed_sessions": []},
            {"variant": "sweep_reclaim"},
        ]
        for bad in bad_values:
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    clean_parameters("asia_fade", bad)

    def test_a_strategy_without_settings_refuses_any(self):
        with self.assertRaises(ValueError):
            clean_parameters("validation_trivial", {"fixed_stop": 20})

    def test_changes_are_described_briefly(self):
        text = describe_changes({"fixed_stop": 20.0, "allowed_sessions": ["London", "New York"]})
        self.assertEqual(text, "fixed_stop=20.0, allowed_sessions=London/New York")


class WorkerReadsSettingsTests(unittest.TestCase):
    def test_worker_puts_the_saved_settings_on_the_strategy(self):
        from strategies.registry import build_strategy

        strategy = build_strategy("asia_fade", "H1", None, "EURUSD")
        self.assertEqual(strategy.parameters, {})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "parameters.json"
            path.write_text(json.dumps({"fixed_stop": 20.0, "sl_mode": "fixed"}))
            with open(path, "r", encoding="utf-8") as handle:
                strategy.parameters = json.load(handle)
        self.assertEqual(strategy.parameters["sl_mode"], "fixed")
        self.assertEqual(strategy.parameters["fixed_stop"], 20.0)


if __name__ == "__main__":
    unittest.main()
