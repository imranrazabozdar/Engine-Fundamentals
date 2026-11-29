"""Build the per-wallet metric table, apply swing-trader gates, rank the top N."""
from __future__ import annotations

import logging
import sqlite3

import numpy as np
import pandas as pd

from . import config
from .metrics import compute_wallet_metrics

log = logging.getLogger(__name__)

# +1 = higher is better
DIRECTIONS = {"r_expectancy": 1, "profit_factor": 1, "consistency": 1}


def load_account_values(conn: sqlite3.Connection) -> dict[str, float]:
    df = pd.read_sql_query(
        "SELECT eth_address, account_value FROM leaderboard "
        "WHERE fetched_at = (SELECT MAX(fetched_at) FROM leaderboard)", conn)
    return dict(zip(df["eth_address"], df["account_value"]))


def kept_wallets(conn: sqlite3.Connection) -> list[str]:
    """Wallets that passed the pre-filter and were not flagged HFT."""
    rows = conn.execute("SELECT address FROM wallets WHERE is_hft = 0").fetchall()
    return [r[0] for r in rows]


def build_wallet_table(conn: sqlite3.Connection, addresses: list[str] | None = None) -> pd.DataFrame:
    if addresses is None:
        addresses = kept_wallets(conn)
    values = load_account_values(conn)
    fills_all = pd.read_sql_query(
        "SELECT user, coin, sz, side, time, closed_pnl, fee FROM fills", conn)
    funding_all = pd.read_sql_query(
        "SELECT user, time, coin, usdc FROM user_funding", conn)
    fills_by_user = dict(list(fills_all.groupby("user")))
    fund_by_user = dict(list(funding_all.groupby("user")))

    rows = []
    for addr in addresses:
        fills = fills_by_user.get(addr)
        if fills is None or fills.empty:
            continue
        m = compute_wallet_metrics(fills, fund_by_user.get(addr), values.get(addr, 0.0))
        rows.append({"address": addr, **m})
    return pd.DataFrame(rows)


def apply_gates(table: pd.DataFrame) -> pd.DataFrame:
    """Swing-trader gates: hold, sample size and profit factor."""
    mask = (
        (table["median_hold_hours"] >= config.MIN_MEDIAN_HOLD_HOURS)
        & (table["round_trips"] >= config.MIN_ROUND_TRIPS)
        & (table["profit_factor"] >= config.MIN_PROFIT_FACTOR)
    )
    return table[mask].copy()


def rank_swing_traders(table: pd.DataFrame, top_n: int = config.TOP_N,
                       weights: dict[str, float] = config.RANK_WEIGHTS) -> pd.DataFrame:
    passed = apply_gates(table)
    if passed.empty:
        return passed
    score = np.zeros(len(passed))
    total_w = 0.0
    for metric, direction in DIRECTIONS.items():
        w = weights.get(metric, 0.0)
        if w == 0:
            continue
        values = passed[metric].astype(float)
        values = values.fillna(-np.inf if direction > 0 else np.inf)
        ranked = values.rank(pct=True, method="average") if direction > 0 \
            else (-values).rank(pct=True, method="average")
        score += w * ranked.to_numpy()
        total_w += w
    passed["score"] = score / total_w if total_w else 0.0
    passed = passed.sort_values("score", ascending=False).head(top_n)
    passed.insert(0, "rank", range(1, len(passed) + 1))
    return passed.reset_index(drop=True)
