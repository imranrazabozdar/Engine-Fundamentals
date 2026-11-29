"""Per-wallet metrics from fills and funding.

Trade reconstruction (per coin, from signed fill sizes: buy = +sz, sell = -sz):
- A round trip opens when the position leaves flat and closes when it returns to flat.
  A flip through zero closes one trade and opens the next.
- Trade net PnL = sum(closed_pnl - fee) of its fills + funding paid/received
  on that coin while the trade was open (funding is signed: positive = received).
- Trades that were already open before the first fill we have are not counted.

Ranking metrics (scale-independent, do not use account size):
- median_hold_hours   median duration of round trips
- round_trips         number of closed round trips
- win_rate            share of round trips with net PnL > 0
- profit_factor       gross wins / |gross losses|, net of fees and funding (capped at 99)
- r_expectancy        mean of (trade net PnL / average losing trade size)
- consistency         share of active trading weeks (by close date) with positive net PnL

Informational only (depend on current account value, which is the only equity
figure public): sharpe, max_drawdown_pct.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

EPS = 1e-12
MS_PER_HOUR = 3_600_000.0
MS_PER_DAY = 86_400_000.0
PF_CAP = 99.0


def _funding_index(funding: pd.DataFrame | None) -> dict:
    if funding is None or len(funding) == 0:
        return {}
    idx = {}
    for coin, g in funding.sort_values("time").groupby("coin"):
        idx[coin] = (g["time"].to_numpy(dtype=np.int64),
                     np.concatenate([[0.0], np.cumsum(g["usdc"].to_numpy(dtype=float))]))
    return idx


def _funding_between(idx: dict, coin: str, t0: int, t1: int) -> float:
    if coin not in idx:
        return 0.0
    times, cum = idx[coin]
    lo = np.searchsorted(times, t0, side="left")
    hi = np.searchsorted(times, t1, side="right")
    return float(cum[hi] - cum[lo])


def build_trades(fills: pd.DataFrame, funding: pd.DataFrame | None = None) -> pd.DataFrame:
    """Reconstruct round trips. Columns: coin, open_t, close_t, hold_ms, pnl_fills,
    funding, net_pnl."""
    fills = fills.sort_values("time")
    fidx = _funding_index(funding)
    pos: dict[str, float] = {}
    cur: dict[str, dict] = {}
    trades: list[dict] = []

    def close(coin: str, t: int):
        tr = cur.pop(coin)
        fund = _funding_between(fidx, coin, tr["open_t"], t)
        trades.append({"coin": coin, "open_t": tr["open_t"], "close_t": t,
                       "hold_ms": t - tr["open_t"], "pnl_fills": tr["pnl"],
                       "funding": fund, "net_pnl": tr["pnl"] + fund})

    for coin, side, sz, t, closed, fee in fills[
            ["coin", "side", "sz", "time", "closed_pnl", "fee"]].itertuples(index=False):
        t = int(t)
        delta = float(sz) if side == "B" else -float(sz)
        prev = pos.get(coin, 0.0)
        new = prev + delta
        pnl = float(closed) - float(fee)

        if abs(prev) < EPS:
            if float(closed) != 0.0 and coin not in cur:
                # Closing a position opened before our window: cannot attribute; skip.
                pos[coin] = new
                continue
            cur[coin] = {"open_t": t, "pnl": pnl}
        elif abs(new) < EPS:
            if coin in cur:
                cur[coin]["pnl"] += pnl
                close(coin, t)
        elif prev * new < 0:  # flip through zero
            if coin in cur:
                cur[coin]["pnl"] += pnl
                close(coin, t)
            cur[coin] = {"open_t": t, "pnl": 0.0}
        else:  # adding to or reducing a same-side position
            if coin in cur:
                cur[coin]["pnl"] += pnl
        pos[coin] = new

    return pd.DataFrame(trades, columns=["coin", "open_t", "close_t", "hold_ms",
                                         "pnl_fills", "funding", "net_pnl"])


def trade_stats(trades: pd.DataFrame) -> dict:
    n = len(trades)
    if n == 0:
        return {"round_trips": 0, "median_hold_hours": 0.0, "win_rate": float("nan"),
                "profit_factor": float("nan"), "r_expectancy": float("nan"),
                "consistency": float("nan"), "net_pnl": 0.0}
    pnl = trades["net_pnl"].to_numpy(dtype=float)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    gross_loss = abs(losses.sum())
    if gross_loss > 0:
        profit_factor = min(wins.sum() / gross_loss, PF_CAP)
    else:
        profit_factor = PF_CAP if wins.sum() > 0 else float("nan")
    avg_loss = abs(losses.mean()) if len(losses) else 0.0
    r_exp = float((pnl / avg_loss).mean()) if avg_loss > 0 else float("nan")

    close_ts = pd.to_datetime(trades["close_t"], unit="ms")
    weekly = trades.groupby(close_ts.dt.to_period("W"))["net_pnl"].sum()
    consistency = float((weekly > 0).mean()) if len(weekly) else float("nan")

    return {
        "round_trips": int(n),
        "median_hold_hours": float(trades["hold_ms"].median() / MS_PER_HOUR),
        "win_rate": float((pnl > 0).mean()),
        "profit_factor": float(profit_factor),
        "r_expectancy": r_exp,
        "consistency": consistency,
        "net_pnl": float(pnl.sum()),
    }


def informational_risk(fills: pd.DataFrame, funding: pd.DataFrame | None,
                       account_value: float) -> dict:
    """Sharpe and max drawdown on daily net PnL scaled by current account value."""
    capital = max(float(account_value), 1.0)
    net = fills["closed_pnl"].astype(float) - fills["fee"].astype(float)
    ts = pd.to_datetime(fills["time"], unit="ms", utc=True)
    daily = net.groupby(ts.dt.floor("D")).sum()
    if funding is not None and len(funding):
        fts = pd.to_datetime(funding["time"], unit="ms", utc=True)
        daily = daily.add(funding.groupby(fts.dt.floor("D"))["usdc"].sum(), fill_value=0.0)
    daily = daily.reindex(pd.date_range(daily.index.min(), daily.index.max(), freq="D", tz="UTC"),
                          fill_value=0.0)
    returns = daily / capital
    std = returns.std(ddof=1) if len(returns) > 1 else float("nan")
    sharpe = (returns.mean() / std * math.sqrt(365)) if std and std > 0 else float("nan")
    equity = daily.cumsum()
    peak = equity.cummax().clip(lower=0.0)
    return {"sharpe": float(sharpe),
            "max_drawdown_pct": float(((peak - equity).max() / capital) * 100)}


def compute_wallet_metrics(fills: pd.DataFrame, funding: pd.DataFrame | None,
                           account_value: float) -> dict:
    trades = build_trades(fills, funding)
    out = trade_stats(trades)
    out.update(informational_risk(fills, funding, account_value))
    out["total_fills"] = int(len(fills))
    out["account_value"] = float(account_value)
    return out
