from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from analysis.two_gs_profitability_study import CHECK_START, FilteredReplay, choose_filter, comparison_status
from engine.models import Direction, Signal


def trade(year, month, day, direction, result):
    opened = datetime(year, month, day, 10, tzinfo=timezone.utc)
    return {"openedAt": opened.isoformat(), "closedAt": (opened + timedelta(minutes=5)).isoformat(),
            "direction": direction, "rMultiple": result}


def test_filter_selection_ignores_the_check_period():
    training = []
    for year, monday, tuesday in ((2024, 8, 9), (2025, 6, 7)):
        training.extend([trade(year, 1, monday, "BUY", 1.0)] * 21)
        training.extend([trade(year, 1, tuesday, "SELL", -1.0)] * 10)
    check_winners = [trade(2026, 1, 6, "SELL", 50.0)] * 100

    selected = choose_filter(training)

    assert selected["label"] == "Skip Tuesday entries"
    assert selected == choose_filter(training + check_winners)
    assert choose_filter(training[:21]) is None


def test_direction_filter_preserves_original_signal_and_exit_method():
    original = Signal(direction=Direction.BUY, sl_mode="structural", structural_stop_price=98.5)
    strategy = SimpleNamespace(on_bar=lambda _: original, close_exit=lambda *_: True)
    context = SimpleNamespace(current_time=CHECK_START)
    allowed = FilteredReplay(strategy, {"kind": "direction", "excluded": "SELL"}, {})
    rejected = FilteredReplay(strategy, {"kind": "direction", "excluded": "BUY"}, {})

    assert allowed.on_bar(context) is original
    assert allowed.close_exit(CHECK_START, Direction.BUY)
    assert rejected.on_bar(context) is None


def test_check_improvement_requires_enough_trades_and_positive_expectancy():
    train = {"trades": 40, "netReturnPercent": 6.0, "expectancyR": 0.12}
    check = {"trades": 30, "netReturnPercent": 4.0, "expectancyR": 0.08}
    baseline = {"check": {"netReturnPercent": 2.0}}

    assert comparison_status({"train": train, "check": check}, baseline) == "improved before cost stress"
    assert comparison_status({"train": train, "check": {**check, "trades": 29}}, baseline) == "small sample"
    assert comparison_status({"train": train, "check": {**check, "expectancyR": -0.01}}, baseline) == "check period negative"
