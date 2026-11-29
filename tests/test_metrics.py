"""Offline tests for metric calculations using synthetic fills."""
import math
import unittest

import pandas as pd

from smartmoney.metrics import compute_wallet_metrics, holding_periods_ms

H = 3_600_000
D = 24 * H


def fill(t, side, sz, closed=0.0, fee=0.0, coin="BTC"):
    return {"coin": coin, "side": side, "sz": sz, "time": t,
            "closed_pnl": closed, "fee": fee, "px": 1.0, "user": "0xabc"}


class MetricsTest(unittest.TestCase):
    def test_hold_periods_round_trip(self):
        df = pd.DataFrame([
            fill(0, "B", 1),          # open long
            fill(5 * H, "A", 1, 10),  # close after 5h
            fill(6 * H, "A", 1),      # open short
            fill(7 * H, "B", 1, 0),   # close after 1h
        ])
        self.assertEqual(holding_periods_ms(df), [5 * H, 1 * H])

    def test_flip_through_zero_splits_trades(self):
        df = pd.DataFrame([
            fill(0, "B", 2),
            fill(2 * H, "A", 3),  # closes long (2h) and opens short
            fill(6 * H, "B", 3),  # closes short (4h)
        ])
        self.assertEqual(holding_periods_ms(df), [2 * H, 4 * H])

    def test_metrics_basic(self):
        df = pd.DataFrame([
            fill(0, "B", 1, closed=0, fee=1),
            fill(1 * H, "A", 1, closed=100, fee=1),
            fill(1 * D, "B", 1, closed=-50, fee=1),
            fill(2 * D, "A", 1, closed=30, fee=1),
        ])
        m = compute_wallet_metrics(df, account_value=1000.0)
        self.assertEqual(m["trade_count"], 3)
        self.assertAlmostEqual(m["net_pnl"], 100 - 50 + 30 - 4)
        # daily net: day0 = -1 + 99 = 98, day1 = -51, day2 = 29
        # cumulative: 98, 47, 76 -> peak 98 to trough 47 = 51 on capital 1000 = 5.1%
        self.assertAlmostEqual(m["max_drawdown_pct"], 5.1, places=6)
        self.assertTrue(math.isfinite(m["sharpe"]))
        self.assertEqual(m["active_days"], 3)


if __name__ == "__main__":
    unittest.main()
