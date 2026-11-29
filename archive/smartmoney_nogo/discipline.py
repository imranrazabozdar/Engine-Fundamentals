"""Step 1: clean the passing wallets and apply discipline gates.

Trade reconstruction here extends metrics.build_trades with the fields the
discipline gates need: entry notional, scale-ins while underwater, direction.
"""
from __future__ import annotations

import logging
import sqlite3

import numpy as np
import pandas as pd

from . import config
from .metrics import EPS, _funding_index, _funding_between, trade_stats

log = logging.getLogger(__name__)

BOUNDARY_HOURS = 24          # drop trades opened inside a wallet's first 24h of fetched data
MIN_TRADES = 40
MIN_MEDIAN_HOLD = 4.0        # hours
MAX_MEDIAN_HOLD = 240.0      # hours (10 days)
MAX_PROFIT_FACTOR = 25.0
MAX_SIZE_CV = 0.65
MAX_REVENGE_MULT = 1.5
MAX_AVG_DOWN_SHARE = 0.10
MAX_TAIL_MULT = 3.0


def detailed_trades(fills: pd.DataFrame, funding: pd.DataFrame | None) -> pd.DataFrame:
    """Round trips with entry notional, direction, scale-ins while underwater."""
    fills = fills.sort_values("time")
    fidx = _funding_index(funding)
    pos: dict[str, float] = {}
    cur: dict[str, dict] = {}
    out: list[dict] = []

    def finalize(coin: str, t: int):
        tr = cur.pop(coin)
        fund = _funding_between(fidx, coin, tr["open_t"], t)
        out.append({"coin": coin, "dir": tr["dir"], "open_t": tr["open_t"], "close_t": t,
                    "hold_ms": t - tr["open_t"], "entry_notional": tr["entry_notional"],
                    "adds_underwater": tr["adds_uw"], "pnl_fills": tr["pnl"],
                    "funding": fund, "net_pnl": tr["pnl"] + fund})

    def new_trade(coin, t, px, qty, sgn, pnl):
        cur[coin] = {"open_t": t, "dir": sgn, "avg": px, "qty": qty,
                     "entry_notional": px * qty, "adds_uw": 0, "pnl": pnl}

    for coin, side, sz, px, t, closed, fee in fills[
            ["coin", "side", "sz", "px", "time", "closed_pnl", "fee"]].itertuples(index=False):
        t = int(t)
        sz, px = float(sz), float(px)
        delta = sz if side == "B" else -sz
        prev = pos.get(coin, 0.0)
        new = prev + delta
        net = float(closed) - float(fee)

        if abs(prev) < EPS:
            if float(closed) == 0.0 or coin in cur:
                new_trade(coin, t, px, abs(delta), np.sign(delta), net)
            pos[coin] = new
            continue

        tr = cur.get(coin)
        if abs(new) < EPS:
            if tr:
                tr["pnl"] += net
                finalize(coin, t)
        elif np.sign(new) != np.sign(prev):
            if tr:
                tr["pnl"] += net
                finalize(coin, t)
            new_trade(coin, t, px, abs(new), np.sign(new), 0.0)
        elif np.sign(delta) == np.sign(prev):  # add
            if tr:
                unreal = (px - tr["avg"]) * tr["dir"] * tr["qty"]
                if unreal < 0:
                    tr["adds_uw"] += 1
                q = tr["qty"] + abs(delta)
                tr["avg"] = (tr["avg"] * tr["qty"] + px * abs(delta)) / q
                tr["qty"] = q
                tr["entry_notional"] = max(tr["entry_notional"], tr["avg"] * q)  # peak exposure
                tr["pnl"] += net
        else:  # reduce, same side remains
            if tr:
                tr["pnl"] += net
                tr["qty"] = abs(new)
        pos[coin] = new

    cols = ["coin", "dir", "open_t", "close_t", "hold_ms", "entry_notional",
            "adds_underwater", "pnl_fills", "funding", "net_pnl"]
    return pd.DataFrame(out, columns=cols)


def wallet_discipline(trades: pd.DataFrame, first_fill_ms: int) -> dict:
    """Apply the Step-1 gates to one wallet's trades. Returns metrics and pass flags."""
    t = trades[trades["open_t"] >= first_fill_ms + BOUNDARY_HOURS * 3_600_000].sort_values("open_t")
    stats = trade_stats(t)
    n = len(t)
    res = {"trades_clean": n, **{f"clean_{k}": v for k, v in stats.items()}}
    if n < 2:
        return {**res, "pass": False, "fail_reason": "trades<2"}

    hold_h = t["hold_ms"].to_numpy() / 3_600_000
    med_hold = float(np.median(hold_h))
    pf = stats["profit_factor"]
    notional = t["entry_notional"].to_numpy(dtype=float)
    cv = float(np.std(notional, ddof=1) / np.mean(notional)) if n > 1 and np.mean(notional) > 0 else np.nan

    pnl = t["net_pnl"].to_numpy(dtype=float)
    # Revenge sizing: the next trade after a losing trade is > 1.5x its size.
    revenge = 0
    for i in range(n - 1):
        if pnl[i] < 0 and notional[i] > 0 and notional[i + 1] / notional[i] > MAX_REVENGE_MULT:
            revenge += 1
    avg_down_share = float((t["adds_underwater"] > 0).mean())
    losses = pnl[pnl < 0]
    if len(losses):
        worst = abs(losses.min())
        med_loss = abs(np.median(losses))
        tail_mult = worst / med_loss if med_loss > 0 else np.inf
    else:
        tail_mult = 0.0

    checks = {
        "median_hold_4_240h": MIN_MEDIAN_HOLD <= med_hold <= MAX_MEDIAN_HOLD,
        "profit_factor_le_25": pf <= MAX_PROFIT_FACTOR,
        "size_cv_le_0.65": cv <= MAX_SIZE_CV,
        "no_revenge_sizing": revenge == 0,
        "avg_down_share_lt_10pct": avg_down_share < MAX_AVG_DOWN_SHARE,
        "tail_loss_le_3x_median": tail_mult <= MAX_TAIL_MULT,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if n < MIN_TRADES:
        failed.insert(0, "trades<40")
    res.update({"median_hold_hours_clean": med_hold, "size_cv": cv,
                "revenge_violations": revenge, "avg_down_share": avg_down_share,
                "tail_loss_mult": tail_mult})
    return {**res, "pass": not failed, "fail_reason": ";".join(failed)}


def load_candidates(conn: sqlite3.Connection) -> list[str]:
    """The wallets that passed the Phase-1 gates (the 56)."""
    from .ranking import build_wallet_table, apply_gates
    table = pd.read_csv(config.OUTPUT_DIR / "all_wallet_metrics.csv")
    return apply_gates(table)["address"].tolist()


def run_discipline(conn: sqlite3.Connection, top_n: int = 20):
    """Returns (wallet_table, disciplined_trades, top_ranked)."""
    from .ranking import rank_swing_traders
    addrs = load_candidates(conn)
    log.info("Candidates from Phase 1: %d", len(addrs))
    fills_all = pd.read_sql_query(
        "SELECT user, coin, sz, px, side, time, closed_pnl, fee FROM fills", conn)
    funding_all = pd.read_sql_query("SELECT user, time, coin, usdc FROM user_funding", conn)
    fills_by = dict(list(fills_all.groupby("user")))
    fund_by = dict(list(funding_all.groupby("user")))

    rows, kept_trades = [], []
    for addr in addrs:
        f = fills_by.get(addr)
        if f is None or f.empty:
            continue
        trades = detailed_trades(f, fund_by.get(addr))
        result = wallet_discipline(trades, int(f["time"].min()))
        rows.append({"address": addr, **result})
        t = trades[trades["open_t"] >= int(f["time"].min()) + BOUNDARY_HOURS * 3_600_000]
        kept_trades.append(t.assign(user=addr))

    table = pd.DataFrame(rows)
    trades_out = pd.concat(kept_trades, ignore_index=True) if kept_trades else pd.DataFrame()
    passed = table[table["pass"]].copy()
    if passed.empty:
        return table, trades_out, pd.DataFrame()

    # Rank the disciplined set on the same scale-independent score as Phase 1.
    ranking_input = passed.rename(columns={
        "clean_round_trips": "round_trips", "median_hold_hours_clean": "median_hold_hours",
        "clean_win_rate": "win_rate", "clean_profit_factor": "profit_factor",
        "clean_r_expectancy": "r_expectancy", "clean_consistency": "consistency",
        "clean_net_pnl": "net_pnl"})
    top = rank_swing_traders(ranking_input, top_n=top_n)
    return table, trades_out[trades_out["user"].isin(top["address"])].reset_index(drop=True), top


def relaxed_top(table: pd.DataFrame, trades: pd.DataFrame, top_n: int = 20) -> pd.DataFrame:
    """RELAXED selection (user-approved deviation from the strict spec).

    Hard gates kept: >=40 clean trades, median hold 4-240h, profit factor <= 25.
    Rate gates (size CV, revenge sizing, averaging down, tail loss) become score
    components: final score = 0.5 * Phase-1 score + 0.5 * discipline score, where the
    discipline score is the mean percentile of the four rate metrics (lower = better).
    """
    hard = table[(table["trades_clean"] >= MIN_TRADES)
                 & (table["median_hold_hours_clean"].between(MIN_MEDIAN_HOLD, MAX_MEDIAN_HOLD))
                 & (table["clean_profit_factor"] <= MAX_PROFIT_FACTOR)].copy()
    if hard.empty:
        return hard
    soft = ["size_cv", "revenge_violations", "avg_down_share", "tail_loss_mult"]
    disc = np.mean([hard[c].astype(float).fillna(np.inf).rank(pct=True, method="average")
                    .to_numpy() for c in soft], axis=0)
    hard["discipline_score"] = 1 - disc  # higher = more disciplined
    p1 = np.mean([hard["clean_r_expectancy"].fillna(-np.inf).rank(pct=True).to_numpy(),
                  hard["clean_profit_factor"].rank(pct=True).to_numpy(),
                  hard["clean_consistency"].fillna(-np.inf).rank(pct=True).to_numpy()], axis=0)
    hard["phase1_score"] = p1
    hard["final_score"] = 0.5 * hard["phase1_score"] + 0.5 * hard["discipline_score"]
    top = hard.sort_values("final_score", ascending=False).head(top_n).reset_index(drop=True)
    top.insert(0, "rank", range(1, len(top) + 1))
    return top
