"""Per-wallet performance metrics computed from raw fills.

Definitions (also documented in README.md):
- net PnL per fill  = closed_pnl - fee
- daily return      = daily net PnL / capital, capital = wallet's current account value
- Sharpe            = mean(daily return) / std(daily return) * sqrt(365)   (0-PnL days included)
- max drawdown %    = largest peak-to-trough fall of cumulative net PnL, as % of capital
- consistency       = share of active weeks with positive net PnL
- trade count       = number of closing fills (fills that realise PnL)
- avg hold hours    = mean time from opening a position to flat (per coin, position-based)
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

EPS = 1e-12
MS_PER_HOUR = 3_600_000.0


def holding_periods_ms(fills: pd.DataFrame) -> list[float]:
    """Durations (ms) of round trips: from flat -> open to back to flat, per coin.

    Position is reconstructed from signed fill sizes (buy = +sz, sell = -sz).
    A flip through zero closes one trade and opens the next.
    Closes that occur before we have seen the opening fill are ignored.
    """
    pos: dict[str, float] = {}
    opened_at: dict[str, int] = {}
    periods: list[float] = []
    for coin, side, sz, t in fills[["coin", "side", "sz", "time"]].itertuples(index=False):
        delta = sz if side == "B" else -sz
        prev = pos.get(coin, 0.0)
        new = prev + delta
        if abs(prev) < EPS and abs(new) >= EPS:
            opened_at[coin] = t
        elif abs(prev) >= EPS and abs(new) < EPS:
            if coin in opened_at:
                periods.append(t - opened_at.pop(coin))
        elif prev * new < 0:  # flipped through zero
            if coin in opened_at:
                periods.append(t - opened_at.pop(coin))
            opened_at[coin] = t
        pos[coin] = new
    return periods


def compute_wallet_metrics(fills: pd.DataFrame, account_value: float) -> dict:
    """Compute ranking metrics for one wallet's fills (DataFrame sorted by time)."""
    fills = fills.sort_values("time").reset_index(drop=True)
    capital = max(float(account_value), 1.0)
    net = fills["closed_pnl"].astype(float) - fills["fee"].astype(float)
    closing = fills["closed_pnl"].astype(float) != 0

    ts = pd.to_datetime(fills["time"], unit="ms", utc=True)
    daily = net.groupby(ts.dt.floor("D")).sum()
    full_days = pd.date_range(daily.index.min(), daily.index.max(), freq="D", tz="UTC")
    daily = daily.reindex(full_days, fill_value=0.0)

    returns = daily / capital
    std = returns.std(ddof=1) if len(returns) > 1 else float("nan")
    sharpe = (returns.mean() / std * math.sqrt(365)) if std and std > 0 else float("nan")

    equity = daily.cumsum()
    peak = equity.cummax().clip(lower=0.0)
    max_dd_pct = float(((peak - equity).max() / capital) * 100)

    weekly = net.groupby(ts.dt.tz_localize(None).dt.to_period("W")).sum()
    consistency = float((weekly > 0).mean()) if len(weekly) else float("nan")

    holds = holding_periods_ms(fills)
    avg_hold_h = float(np.mean(holds) / MS_PER_HOUR) if holds else 0.0

    return {
        "total_fills": int(len(fills)),
        "trade_count": int(closing.sum()),
        "active_days": int(len(daily)),
        "net_pnl": float(net.sum()),
        "sharpe": float(sharpe),
        "max_drawdown_pct": max_dd_pct,
        "consistency": consistency,
        "avg_hold_hours": avg_hold_h,
        "round_trips": len(holds),
        "account_value": float(account_value),
    }
