import unittest
from datetime import datetime, timedelta, timezone

import pandas as pd

from broker.instrument_specs import get_instrument_spec
from engine.models import Direction
from knowledge.asia_levels import AsiaLevelsReport
from knowledge.daily_flip import DailyFlipReport
from knowledge.strategy_sessions import StrategySession
from knowledge.volume_profile import VolumeProfileReport
from strategies.context import MarketFacts, PreviousDayFacts
from strategies.five_thirteen import average_daily_range, evaluate


def facts_for(now, close=1.085, flip=1.090):
    return MarketFacts(
        current_time=now,
        timeframe="M5",
        session=StrategySession(
            name="London", observed_at_utc=now, local_time=now, is_open_window=True
        ),
        average_candle_size=0.0010,
        asia=AsiaLevelsReport(
            observed_at_utc=now,
            session_date=now.date().isoformat(),
            high=1.1000,
            low=1.0800,
            candle_count=12,
            level_mode="wick",
            session_complete=True,
            summary="Asia complete",
        ),
        previous_day=PreviousDayFacts(
            high=1.1100, low=1.0700, close=close, equilibrium=1.0900,
            pivots={"P": 1.0900},
        ),
        daily_flip=DailyFlipReport(
            day=now.date(), level=flip, source_candle_time=pd.Timestamp(now), summary="flip"
        ),
        ema_200=1.0900,
        volume_profile=VolumeProfileReport(
            poc=1.0900, vah=1.1000, val=1.0800, bin_size=0.0002,
            value_area_fraction=0.7, source="tick_approx", approximate=True,
            candle_count=20, summary="profile",
        ),
    )


class FiveThirteenTests(unittest.TestCase):
    def test_average_daily_range_uses_completed_days_only(self):
        rows = []
        start = datetime(2026, 1, 5, tzinfo=timezone.utc)
        # Two completed days with ranges 0.0100 and 0.0200.
        for offset, (high, low) in enumerate([(1.10, 1.09), (1.11, 1.09)]):
            rows.append({
                "time": start + timedelta(days=offset),
                "open": 1.09, "high": high, "low": low, "close": 1.095,
            })
        # Current (partial) day must be ignored.
        rows.append({
            "time": start + timedelta(days=2),
            "open": 1.09, "high": 1.50, "low": 0.50, "close": 1.09,
        })
        self.assertAlmostEqual(average_daily_range(pd.DataFrame(rows), 14), 0.015)

    def test_bearish_bias_sells_through_poc(self):
        start = datetime(2026, 1, 5, tzinfo=timezone.utc)
        rows = [
            {"time": start, "open": 1.09, "high": 1.10, "low": 1.09, "close": 1.095},
            {"time": start + timedelta(days=1), "open": 1.09, "high": 1.11, "low": 1.09, "close": 1.095},
            {"time": start + timedelta(days=2, hours=8), "open": 1.092, "high": 1.093, "low": 1.090, "close": 1.091},
            {"time": start + timedelta(days=2, hours=8, minutes=5), "open": 1.091, "high": 1.093, "low": 1.086, "close": 1.087},
        ]
        candles = pd.DataFrame(rows)
        now = candles["time"].iloc[-1].to_pydatetime() + timedelta(minutes=5)
        signal = evaluate(candles, facts_for(now), get_instrument_spec("NAS100"))
        self.assertIsNotNone(signal)
        self.assertEqual(signal.direction, Direction.SELL)
        self.assertGreater(signal.structural_stop_price, signal.structural_target_price)

    def test_neutral_bias_does_nothing(self):
        start = datetime(2026, 1, 5, tzinfo=timezone.utc)
        rows = [
            {"time": start, "open": 1.09, "high": 1.10, "low": 1.09, "close": 1.095},
            {"time": start + timedelta(days=1), "open": 1.09, "high": 1.11, "low": 1.09, "close": 1.095},
            {"time": start + timedelta(days=2), "open": 1.09, "high": 1.11, "low": 1.09, "close": 1.095},
        ]
        now = start + timedelta(days=2, minutes=5)
        facts = facts_for(now)
        facts = MarketFacts(
            **{**facts.__dict__,
               "previous_day": PreviousDayFacts(None, None, None, None, {})}
        )
        self.assertIsNone(evaluate(pd.DataFrame(rows), facts, get_instrument_spec("NAS100")))


if __name__ == "__main__":
    unittest.main()
