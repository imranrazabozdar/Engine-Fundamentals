"""Offline tests for trade reconstruction and metrics using synthetic fills."""
import math
import unittest

import pandas as pd

from smartmoney.metrics import build_trades, compute_wallet_metrics, trade_stats

H = 3_600_000
D = 24 * H


def fill(t, side, sz, closed=0.0, fee=0.0, coin="BTC"):
    return {"coin": coin, "side": side, "sz": sz, "time": t,
            "closed_pnl": closed, "fee": fee, "user": "0xabc"}


class TradeTest(unittest.TestCase):
    def test_round_trip_hold_and_pnl(self):
        df = pd.DataFrame([
            fill(0, "B", 1, fee=1),
            fill(5 * H, "A", 1, closed=10, fee=1),   # closes after 5h, net 8
            fill(6 * H, "A", 1, fee=1),              # opens short
            fill(7 * H, "B", 1, closed=-4, fee=1),   # closes after 1h, net -6
        ])
        t = build_trades(df)
        self.assertEqual(list(t["hold_ms"]), [5 * H, 1 * H])
        self.assertEqual(list(t["net_pnl"]), [8.0, -6.0])

    def test_flip_through_zero_splits_trades(self):
        df = pd.DataFrame([
            fill(0, "B", 2),
            fill(2 * H, "A", 3, closed=5),   # closes long (2h), opens short
            fill(6 * H, "B", 3, closed=-1),  # closes short (4h)
        ])
        t = build_trades(df)
        self.assertEqual(list(t["hold_ms"]), [2 * H, 4 * H])
        self.assertEqual(list(t["net_pnl"]), [5.0, -1.0])

    def test_funding_attributed_to_open_trade(self):
        df = pd.DataFrame([
            fill(0, "B", 1),
            fill(10 * H, "A", 1, closed=20),
        ])
        funding = pd.DataFrame([
            {"user": "0xabc", "time": 1 * H, "coin": "BTC", "usdc": -3.0},
            {"user": "0xabc", "time": 20 * H, "coin": "BTC", "usdc": -9.0},  # after close
            {"user": "0xabc", "time": 2 * H, "coin": "ETH", "usdc": -9.0},   # other coin
        ])
        t = build_trades(df, funding)
        self.assertAlmostEqual(t.iloc[0]["funding"], -3.0)
        self.assertAlmostEqual(t.iloc[0]["net_pnl"], 17.0)

    def test_pre_window_close_is_skipped(self):
        df = pd.DataFrame([
            fill(0, "A", 1, closed=50),  # closes a position opened before the window
            fill(H, "B", 1),
            fill(3 * H, "A", 1),              # opens short
            fill(4 * H, "B", 1, closed=2),    # closes short after 1h
        ])
        t = build_trades(df)
        self.assertEqual(len(t), 1)
        self.assertEqual(t.iloc[0]["hold_ms"], 1 * H)


class StatsTest(unittest.TestCase):
    def test_profit_factor_and_r_expectancy(self):
        trades = pd.DataFrame({
            "coin": ["BTC"] * 4, "open_t": [0] * 4,
            "close_t": [i * D for i in range(4)], "hold_ms": [5 * H] * 4,
            "pnl_fills": [0] * 4, "funding": [0] * 4,
            "net_pnl": [30.0, -10.0, 20.0, -10.0],
        })
        s = trade_stats(trades)
        self.assertEqual(s["round_trips"], 4)
        self.assertAlmostEqual(s["profit_factor"], 2.5)          # 50 / 20
        self.assertAlmostEqual(s["win_rate"], 0.5)
        self.assertAlmostEqual(s["r_expectancy"], (3 - 1 + 2 - 1) / 4)  # avg loss 10
        self.assertAlmostEqual(s["median_hold_hours"], 5.0)

    def test_consistency_counts_active_weeks(self):
        week = 7 * D
        trades = pd.DataFrame({
            "coin": ["BTC"] * 3, "open_t": [0] * 3,
            "close_t": [0, week, 2 * week], "hold_ms": [H] * 3,
            "pnl_fills": [0] * 3, "funding": [0] * 3,
            "net_pnl": [5.0, -1.0, 2.0],
        })
        self.assertAlmostEqual(trade_stats(trades)["consistency"], 2 / 3)

    def test_wallet_metrics_end_to_end(self):
        df = pd.DataFrame([
            fill(0, "B", 1, fee=1),
            fill(1 * H, "A", 1, closed=100, fee=1),
            fill(1 * D, "B", 1, fee=1),
            fill(2 * D, "A", 1, closed=-50, fee=1),
        ])
        m = compute_wallet_metrics(df, None, account_value=1000.0)
        self.assertEqual(m["round_trips"], 2)
        self.assertAlmostEqual(m["net_pnl"], 98 - 52)
        self.assertTrue(math.isfinite(m["sharpe"]))


if __name__ == "__main__":
    unittest.main()
