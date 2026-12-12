import os
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

from ctrader_open_api import EndPoints

from data.live_feed import AccountFacts, BrokerSymbolInfo, Candle, LiveQuote
from data.live_feed_manager import LiveFeedManager


class LiveFeedManagerTests(unittest.TestCase):
    def test_disabled_feed_stays_disconnected_without_creating_a_client(self):
        environment = {
            "CTRADER_FEED_ENABLED": "false",
            "CTRADER_ENV": "demo",
        }
        with patch.dict(os.environ, environment, clear=True):
            with patch("data.live_feed.Client") as client_class:
                manager = LiveFeedManager()
                manager.start()

        snapshot = manager.get_snapshot()
        self.assertEqual(snapshot["connectionState"], "Disconnected")
        self.assertIn("disabled", snapshot["message"])
        client_class.assert_not_called()

    def test_live_environment_starts_data_feed_on_live_endpoint(self):
        environment = {
            "CTRADER_FEED_ENABLED": "true",
            "CTRADER_ENV": "live",
            "CTRADER_CLIENT_ID": "test-client",
            "CTRADER_SECRET": "test-secret",
            "CTRADER_ACCESS_TOKEN": "test-token",
            "CTRADER_ACCOUNT_ID": "123456",
        }
        with (
            patch.dict(os.environ, environment, clear=True),
            patch("data.live_feed.Client") as client_class,
        ):
            manager = LiveFeedManager()
            with patch.object(manager, "_run_feed") as run_feed:
                manager.start()
                manager._thread.join(timeout=1)

        snapshot = manager.get_snapshot()
        self.assertEqual(snapshot["connectionState"], "Connecting")
        self.assertEqual(snapshot["environment"], "Live")
        self.assertIn("Live market-data feed", snapshot["message"])
        self.assertEqual(client_class.call_args.args[0], EndPoints.PROTOBUF_LIVE_HOST)
        run_feed.assert_called_once()

    def test_unknown_environment_is_rejected_before_client_creation(self):
        environment = {
            "CTRADER_FEED_ENABLED": "true",
            "CTRADER_ENV": "invalid",
        }
        with patch.dict(os.environ, environment, clear=True):
            with patch("data.live_feed.Client") as client_class:
                manager = LiveFeedManager()
                manager.start()

        snapshot = manager.get_snapshot()
        self.assertEqual(snapshot["connectionState"], "Error")
        self.assertIn("CTRADER_ENV", snapshot["message"])
        client_class.assert_not_called()

    def test_missing_credentials_are_reported_without_creating_a_client(self):
        environment = {
            "CTRADER_FEED_ENABLED": "true",
            "CTRADER_ENV": "demo",
        }
        with patch.dict(os.environ, environment, clear=True):
            with patch("data.live_feed.Client") as client_class:
                manager = LiveFeedManager()
                manager.start()

        snapshot = manager.get_snapshot()
        self.assertEqual(snapshot["connectionState"], "Error")
        self.assertIn("CTRADER_CLIENT_ID", snapshot["message"])
        client_class.assert_not_called()

    def test_snapshot_contains_quote_and_only_closed_candle_data(self):
        manager = LiveFeedManager()
        quote_time = datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc)
        candle_time = datetime(2026, 1, 5, 11, 55, tzinfo=timezone.utc)
        manager._record_feed_status("subscribed", "Receiving EURUSD data.")
        manager._record_quote(
            LiveQuote(
                symbol="EURUSD",
                time=quote_time,
                bid=1.1,
                ask=1.1001,
            )
        )
        manager._record_closed_candle(
            Candle(
                symbol="EURUSD",
                timeframe="M5",
                time=candle_time,
                open=1.1,
                high=1.101,
                low=1.099,
                close=1.1005,
                volume=10,
            )
        )

        snapshot = manager.get_snapshot()

        self.assertEqual(snapshot["connectionState"], "Connected")
        self.assertEqual(snapshot["quote"]["bid"], 1.1)
        self.assertEqual(snapshot["quote"]["time"], quote_time.isoformat())
        self.assertEqual(snapshot["lastClosedCandle"]["time"], candle_time.isoformat())
        self.assertEqual(snapshot["lastClosedCandle"]["timeframe"], "M5")

    def test_completed_m1_candle_builds_and_stores_a_market_snapshot(self):
        manager = LiveFeedManager()
        self.addCleanup(manager.stop)
        observed_at = datetime(2026, 1, 5, 12, 1, tzinfo=timezone.utc)
        m1_candle = Candle(
            symbol="EURUSD",
            timeframe="M1",
            time=observed_at - timedelta(minutes=1),
            open=1.1,
            high=1.101,
            low=1.099,
            close=1.1005,
            volume=10,
        )
        quote = LiveQuote(
            symbol="EURUSD",
            time=observed_at,
            bid=1.1,
            ask=1.1001,
        )
        manager._record_quote(quote)

        with patch(
            "data.live_feed_manager.build_market_snapshot",
            return_value={"as_of": observed_at, "entry_criteria_evaluated": False},
        ) as build_snapshot:
            manager._record_closed_candle(m1_candle)
            self.assertTrue(manager._market_snapshot_update_complete.wait(timeout=2))

        snapshot = manager.get_snapshot()
        self.assertEqual(snapshot["candleHistoryCounts"]["M1"], 1)
        self.assertEqual(snapshot["lastClosedCandles"]["M1"]["timeframe"], "M1")
        self.assertEqual(manager.get_market_snapshot()["as_of"], observed_at)
        self.assertEqual(build_snapshot.call_count, 1)
        self.assertEqual(build_snapshot.call_args.args[1], observed_at)

    def test_completed_m1_candle_does_not_wait_for_snapshot_calculation(self):
        manager = LiveFeedManager()
        self.addCleanup(manager.stop)
        observed_at = datetime(2026, 1, 5, 12, 1, tzinfo=timezone.utc)
        snapshot_started = Event()
        allow_snapshot_to_finish = Event()
        m1_candle = Candle(
            symbol="EURUSD",
            timeframe="M1",
            time=observed_at - timedelta(minutes=1),
            open=1.1,
            high=1.101,
            low=1.099,
            close=1.1005,
            volume=10,
        )

        def wait_for_snapshot_release(*_args):
            snapshot_started.set()
            allow_snapshot_to_finish.wait(timeout=2)
            return {"as_of": observed_at, "entry_criteria_evaluated": False}

        with patch(
            "data.live_feed_manager.build_market_snapshot",
            side_effect=wait_for_snapshot_release,
        ):
            manager._record_closed_candle(m1_candle)
            self.assertTrue(snapshot_started.wait(timeout=1))
            self.assertFalse(manager._market_snapshot_update_complete.is_set())
            allow_snapshot_to_finish.set()
            self.assertTrue(manager._market_snapshot_update_complete.wait(timeout=2))

        self.assertEqual(manager.get_market_snapshot()["as_of"], observed_at)

    def test_snapshot_calculation_error_is_reported_in_live_status(self):
        manager = LiveFeedManager()
        self.addCleanup(manager.stop)
        observed_at = datetime(2026, 1, 5, 12, 1, tzinfo=timezone.utc)
        m1_candle = Candle(
            symbol="EURUSD",
            timeframe="M1",
            time=observed_at - timedelta(minutes=1),
            open=1.1,
            high=1.101,
            low=1.099,
            close=1.1005,
            volume=10,
        )

        with (
            patch(
                "data.live_feed_manager.build_market_snapshot",
                side_effect=ValueError("Invalid snapshot input."),
            ),
            patch("data.live_feed_manager.logger.exception") as log_exception,
        ):
            manager._record_closed_candle(m1_candle)
            self.assertTrue(manager._market_snapshot_update_complete.wait(timeout=2))

        self.assertEqual(
            manager.get_snapshot()["marketSnapshotError"],
            "Invalid snapshot input.",
        )
        log_exception.assert_called_once()

    def test_account_facts_snapshot_contains_broker_values_and_calculation_note(self):
        manager = LiveFeedManager()
        observed_at = datetime.now(timezone.utc)
        facts = AccountFacts(
            account_id=123456,
            observed_at=observed_at,
            balance_received_at=observed_at,
            unrealized_pnl_received_at=observed_at,
            balance=100.0,
            net_unrealized_pnl=1.5,
            equity=101.5,
            leverage=50.0,
            deposit_asset_id=1,
            equity_calculation="balance + net unrealized PnL",
            equity_note="Potential closing commissions are excluded.",
        )

        manager._record_account_facts(facts)
        snapshot = manager.get_account_facts()

        self.assertEqual(snapshot["accountId"], 123456)
        self.assertEqual(snapshot["equity"], 101.5)
        self.assertEqual(snapshot["leverage"], 50.0)
        self.assertEqual(snapshot["equityCalculation"], "balance + net unrealized PnL")

    def test_disconnecting_clears_account_facts(self):
        manager = LiveFeedManager()
        facts = AccountFacts(
            account_id=123456,
            observed_at=datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
            balance_received_at=datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
            unrealized_pnl_received_at=datetime(2026, 1, 5, 12, 0, tzinfo=timezone.utc),
            balance=100.0,
            net_unrealized_pnl=1.5,
            equity=101.5,
            leverage=50.0,
            deposit_asset_id=1,
            equity_calculation="balance + net unrealized PnL",
            equity_note="Potential closing commissions are excluded.",
        )
        manager._record_account_facts(facts)

        manager._record_feed_status("disconnected", "cTrader disconnected.")

        self.assertIsNone(manager.get_account_facts())

    def test_account_facts_older_than_two_refresh_intervals_are_unavailable(self):
        manager = LiveFeedManager()
        observed_at = datetime.now(timezone.utc) - timedelta(minutes=2)
        manager._record_account_facts(
            AccountFacts(
                account_id=123456,
                observed_at=observed_at,
                balance_received_at=observed_at,
                unrealized_pnl_received_at=observed_at,
                balance=100.0,
                net_unrealized_pnl=1.5,
                equity=101.5,
                leverage=50.0,
                deposit_asset_id=1,
                equity_calculation="balance + net unrealized PnL",
                equity_note="Potential closing commissions are excluded.",
            )
        )

        self.assertIsNone(manager.get_account_facts())

    def test_broker_symbol_info_is_stored_and_cleared_on_disconnect(self):
        manager = LiveFeedManager()
        symbol_info = BrokerSymbolInfo(
            symbol="EURUSD",
            symbol_id=7,
            base_asset_id=1,
            quote_asset_id=2,
            digits=5,
            pip_position=4,
            lot_size_cents=10000000,
            minimum_volume_cents=100000,
            volume_step_cents=100000,
            maximum_volume_cents=50000000,
        )

        manager._record_symbol_info(symbol_info)
        self.assertEqual(manager.get_symbol_info(), symbol_info)

        manager._record_feed_status("disconnected", "cTrader disconnected.")
        self.assertIsNone(manager.get_symbol_info())


    def test_stored_symbol_specs_survive_disconnect_and_restart_but_not_symbol_change(self):
        symbol_info = BrokerSymbolInfo("EURUSD", 7, 1, 2, 5, 4, 10000000, 100000, 100000, 50000000)
        with TemporaryDirectory() as folder, patch(
            "data.live_feed_manager.BACKTEST_BROKER_CACHE", Path(folder)
        ), patch.dict(os.environ, {"CTRADER_ENV": "demo", "CTRADER_ACCOUNT_ID": "123"}, clear=True):
            manager = LiveFeedManager()
            manager._feed = object()
            manager._record_symbol_info(symbol_info)
            manager._record_feed_status("disconnected", "cTrader disconnected.")
            self.assertIsNone(manager.get_symbol_info())
            restarted = LiveFeedManager()
            self.assertEqual(restarted.get_stored_backtest_symbol_info(), symbol_info)

            with patch.dict(os.environ, {"CTRADER_ENV": "live"}):
                self.assertIsNone(LiveFeedManager().get_stored_backtest_symbol_info())
            with patch.dict(os.environ, {"CTRADER_ACCOUNT_ID": "456"}):
                self.assertIsNone(LiveFeedManager().get_stored_backtest_symbol_info())

            manager._record_symbol_info(None)
            self.assertIsNone(restarted.get_stored_backtest_symbol_info())


if __name__ == "__main__":
    unittest.main()
