"""Compute metrics for all stored wallets, keep swing traders, rank the top N."""
from __future__ import annotations

import logging
import sqlite3

import numpy as np
import pandas as pd

from . import config
from .metrics import compute_wallet_metrics

log = logging.getLogger(__name__)

# +1 = higher is better, -1 = lower is better
DIRECTIONS = {
    "sharpe": 1,
    "max_drawdown_pct": -1,
    "consistency": 1,
    "trade_count": 1,
    "avg_hold_hours": 1,
}


def load_fills(conn: sqlite3.Connection) -> pd.DataFrame:
    return pd.read_sql_query(
        "SELECT user, coin, px, sz, side, time, closed_pnl, fee FROM fills", conn)


def load_account_values(conn: sqlite3.Connection) -> dict[str, float]:
    """Latest leaderboard account value per wallet."""
    df = pd.read_sql_query(
        "SELECT eth_address, account_value FROM leaderboard "
        "WHERE fetched_at = (SELECT MAX(fetched_at) FROM leaderboard)", conn)
    return dict(zip(df["eth_address"], df["account_value"]))


def build_wallet_table(conn: sqlite3.Connection) -> pd.DataFrame:
    fills = load_fills(conn)
    values = load_account_values(conn)
    rows = []
    for user, group in fills.groupby("user"):
        m = compute_wallet_metrics(group, values.get(user, 0.0))
        rows.append({"address": user, **m})
    return pd.DataFrame(rows)


def rank_swing_traders(table: pd.DataFrame, top_n: int = config.TOP_N,
                       min_hold_hours: float = config.SWING_MIN_HOLD_HOURS,
                       weights: dict[str, float] = config.RANK_WEIGHTS) -> pd.DataFrame:
    """Filter to swing traders and return the top_n by weighted percentile score."""
    swing = table[table["avg_hold_hours"] > min_hold_hours].copy()
    if swing.empty:
        return swing
    score = np.zeros(len(swing))
    total_w = 0.0
    for metric, direction in DIRECTIONS.items():
        w = weights.get(metric, 0.0)
        if w == 0:
            continue
        values = swing[metric].astype(float).fillna(
            -np.inf if direction > 0 else np.inf)
        pct = values.rank(pct=True, method="average") if direction > 0 \
            else (-values).rank(pct=True, method="average")
        score += w * pct.to_numpy()
        total_w += w
    swing["score"] = score / total_w if total_w else 0.0
    swing = swing.sort_values("score", ascending=False).head(top_n)
    swing.insert(0, "rank", range(1, len(swing) + 1))
    return swing.reset_index(drop=True)
