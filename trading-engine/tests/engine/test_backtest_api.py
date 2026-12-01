import unittest
from uuid import uuid4

from fastapi import HTTPException

import api


class BacktestDeleteEndpointTests(unittest.TestCase):
    def test_delete_route_removes_a_saved_backtest(self):
        backtest_id = f"delete-test-{uuid4()}"
        api.BACKTESTS[backtest_id] = {"id": backtest_id}
        try:
            response = api.delete_backtest(backtest_id)

            self.assertEqual(response, {"deleted": True, "id": backtest_id})
            self.assertNotIn(backtest_id, api.BACKTESTS)
            self.assertTrue(
                any(
                    route.path == "/api/backtests/{backtest_id}"
                    and "DELETE" in route.methods
                    for route in api.app.routes
                )
            )
        finally:
            api.BACKTESTS.pop(backtest_id, None)

    def test_delete_unknown_backtest_returns_not_found(self):
        with self.assertRaises(HTTPException) as error:
            api.delete_backtest(f"missing-{uuid4()}")

        self.assertEqual(error.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
