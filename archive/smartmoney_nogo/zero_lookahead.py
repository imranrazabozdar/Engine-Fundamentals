"""Zero-lookahead wallet-consensus test.

1. Wallet selection uses only fills and funding strictly before CUTOFF_MS.
2. Universe: perps with 24h notional volume >= $15M (top 30 by volume, after the floor).
3. Out-of-sample test: entries from CUTOFF_MS to the last stored candle.

Interpretations (stated in the output):
- Consensus dedupe: wallet entries on the same coin+direction within 60s are one burst;
  a burst counts once toward the >= 2 distinct wallets requirement.
- Crowding: summed funding over the prior 8 hourly settlements, against 0.02%.
- Universe is selected from today's 24h volume snapshot (the API has no historical
  volume query here), so the universe itself carries lookahead. See the output notes.
"""
from __future__ import annotations

import logging
import sqlite3

import numpy as np
import pandas as pd

from . import config
from .backtest import (WARMUP, entry_index, funding_sum, load_candles, load_funding,
                       simulate, summarize, wilson_lower)
from .discipline import detailed_trades, wallet_discipline

log = logging.getLogger(__name__)

CUTOFF_MS = int(pd.Timestamp("2026-03-24", tz="UTC").timestamp() * 1000)
MIN_VOLUME_USD = 15_000_000
UNIVERSE_N = 30
WALLET_N = 25
MIN_TRADES_PRE = 25
CONSENSUS_WINDOW_MS = 12 * 3_600_000
DEDUPE_MS = 60_000
TIGHT = {"sl_mult": 1.5, "tp_mult": 3.0, "max_hold": 18}
WIDE = {"sl_mult": 2.5, "tp_mult": 5.0, "max_hold": 30}
CROWD_8H = 0.0002         # +0.02% over 8 settlements
RSI_LONG_MAX, RSI_SHORT_MIN = 70, 30
GO = {"trades": 100, "pf": 1.30, "wilson_lb": 0.40, "max_dd": 20.0}


# ------------------------------------------------------------ universe
def select_universe() -> list[str]:
    df = pd.read_csv(config.OUTPUT_DIR / "universe_24h_volume.csv")
    df = df[df["vol24h"] >= MIN_VOLUME_USD].sort_values("vol24h", ascending=False)
    return df["coin"].head(UNIVERSE_N).tolist()


# ------------------------------------------------------- pre-cutoff selection
def select_wallets(conn: sqlite3.Connection) -> pd.DataFrame:
    pool = [r[0] for r in conn.execute("SELECT address FROM wallets WHERE is_hft = 0")]
    fills = pd.read_sql_query(
        "SELECT user, coin, sz, px, side, time, closed_pnl, fee FROM fills WHERE time < ?",
        conn, params=(CUTOFF_MS,))
    fund = pd.read_sql_query(
        "SELECT user, time, coin, usdc FROM user_funding WHERE time < ?",
        conn, params=(CUTOFF_MS,))
    fills_by = dict(list(fills.groupby("user")))
    fund_by = dict(list(fund.groupby("user")))

    rows = []
    for addr in pool:
        f = fills_by.get(addr)
        if f is None or f.empty:
            continue
        trades = detailed_trades(f, fund_by.get(addr))
        res = wallet_discipline(trades, int(f["time"].min()))
        rows.append({"address": addr, **res})
    table = pd.DataFrame(rows)

    hard = table[(table["trades_clean"] >= MIN_TRADES_PRE)
                 & (table["median_hold_hours_clean"].between(4, 240))
                 & (table["clean_profit_factor"] <= 25.0)].copy()
    if hard.empty:
        return hard
    soft = ["size_cv", "revenge_violations", "avg_down_share", "tail_loss_mult"]
    disc = np.mean([hard[c].astype(float).fillna(np.inf).rank(pct=True).to_numpy()
                    for c in soft], axis=0)
    hard["discipline_score"] = 1 - disc
    hard["r_pct"] = hard["clean_r_expectancy"].fillna(-np.inf).rank(pct=True).to_numpy()
    hard["composite"] = 0.5 * hard["discipline_score"] + 0.5 * hard["r_pct"]
    top = hard.sort_values("composite", ascending=False).head(WALLET_N).reset_index(drop=True)
    top.insert(0, "rank", range(1, len(top) + 1))
    log.info("Pool %d; passed pre-cutoff hard gates %d; selected %d",
             len(pool), len(hard), len(top))
    return top


# ------------------------------------------------------------ signals
def post_cutoff_events(conn, wallets: list[str], universe: list[str], candles_by) -> pd.DataFrame:
    fills = pd.read_sql_query(
        "SELECT user, coin, sz, px, side, time, closed_pnl, fee FROM fills "
        f"WHERE user IN ({','.join('?' * len(wallets))})", conn, params=wallets)
    fund = pd.read_sql_query(
        f"SELECT user, time, coin, usdc FROM user_funding WHERE user IN ({','.join('?' * len(wallets))})",
        conn, params=wallets)
    fund_by = dict(list(fund.groupby("user")))
    rows = []
    for addr, f in fills.groupby("user"):
        tr = detailed_trades(f, fund_by.get(addr))
        tr = tr[(tr["open_t"] >= CUTOFF_MS) & tr["coin"].isin(universe)]
        for r in tr.itertuples(index=False):
            c = candles_by[r.coin]
            i = entry_index(c, int(r.open_t))
            if i < WARMUP or i >= len(c):
                continue
            rows.append({"coin": r.coin, "dir": int(r.dir), "t_signal": int(r.open_t),
                         "i": i, "t_entry": int(c.at[i, "t"]), "wallet": addr})
    ev = pd.DataFrame(rows)
    if ev.empty:
        return ev
    return ev.sort_values("t_entry").reset_index(drop=True)


def dedupe_bursts(ev: pd.DataFrame) -> pd.DataFrame:
    """Keep the first wallet entry of each same-coin, same-direction burst within 60s."""
    out = []
    for _, g in ev.groupby(["coin", "dir"]):
        g = g.sort_values("t_entry")
        last_kept = None
        for r in g.itertuples(index=False):
            if last_kept is not None and r.t_entry - last_kept <= DEDUPE_MS:
                continue
            out.append(r._asdict())
            last_kept = r.t_entry
    return pd.DataFrame(out).sort_values("t_entry").reset_index(drop=True)


def consensus(ev: pd.DataFrame) -> pd.DataFrame:
    """Triggers where >= 2 distinct wallets enter the same coin+direction within 12h."""
    out = []
    for (coin, d), g in ev.groupby(["coin", "dir"]):
        g = g.sort_values("t_entry")
        times, wallets = g["t_entry"].to_numpy(), g["wallet"].to_numpy()
        for k in range(len(g)):
            lo = np.searchsorted(times, times[k] - CONSENSUS_WINDOW_MS, "left")
            if len(set(wallets[lo:k + 1])) >= 2:
                r = g.iloc[k]
                out.append({"coin": coin, "dir": d, "i": int(r["i"]), "t_entry": int(r["t_entry"]),
                            "wallet": r["wallet"]})
    res = pd.DataFrame(out)
    if res.empty:
        return res
    return res.drop_duplicates(["coin", "dir", "i"]).sort_values("t_entry").reset_index(drop=True)


def tech_crowd_mask(sig: pd.DataFrame, candles_by, funds) -> pd.Series:
    keep = []
    for r in sig.itertuples(index=False):
        c = candles_by[r.coin]
        i = r.i
        trend_long = c.at[i - 1, "ema20"] > c.at[i - 1, "ema50"]
        rsi = c.at[i - 1, "rsi"]
        s8 = funding_sum(funds[r.coin], r.t_entry - 8 * 3_600_000, r.t_entry - 1)
        if r.dir == 1:
            ok = trend_long and rsi < RSI_LONG_MAX and s8 < CROWD_8H
        else:
            ok = (not trend_long) and rsi > RSI_SHORT_MIN and s8 > -CROWD_8H
        keep.append(bool(ok))
    return pd.Series(keep, index=sig.index)


def simulate_all(sig: pd.DataFrame, candles_by, funds, params: dict) -> list[dict]:
    out = []
    for r in sig.itertuples(index=False):
        s = simulate(candles_by[r.coin], funds[r.coin], int(r.i), int(r.dir), **params)
        if s:
            out.append({"coin": r.coin, "t_entry": s["t_entry"], **s})
    return out


# ------------------------------------------------------------ main
def run(conn: sqlite3.Connection):
    universe = select_universe()
    log.info("Universe (>= $15M 24h volume): %s", universe)
    wallets_df = select_wallets(conn)
    wallets = wallets_df["address"].tolist()

    candles_by = {c: load_candles(conn, c) for c in universe}
    funds = {c: load_funding(conn, c) for c in universe}
    ev = post_cutoff_events(conn, wallets, universe, candles_by)

    base_sig = dedupe_bursts(ev).drop_duplicates(["coin", "dir", "i"])
    cons_sig = consensus(dedupe_bursts(ev))
    layer_b_sig = cons_sig[tech_crowd_mask(cons_sig, candles_by, funds).to_numpy()] \
        if not cons_sig.empty else cons_sig

    results = {
        "1 Baseline (blind copy top 25)": summarize(
            [t for t in simulate_all(base_sig, candles_by, funds, TIGHT)]),
        "2 Layer A (2+ wallets consensus 12h)": summarize(
            simulate_all(cons_sig, candles_by, funds, TIGHT) if len(cons_sig) else []),
        "3 Layer B (+ technical & crowding)": summarize(
            simulate_all(layer_b_sig, candles_by, funds, TIGHT) if len(layer_b_sig) else []),
        "4 Layer B-Wide (2.5x/5.0x ATR, 120h)": summarize(
            simulate_all(layer_b_sig, candles_by, funds, WIDE) if len(layer_b_sig) else []),
    }
    table = pd.DataFrame(results).T
    table["GO"] = [
        "GO" if (r["OOS trades"] >= GO["trades"] and r["Net PF"] >= GO["pf"]
                 and r["Wilson 95% LB"] > GO["wilson_lb"] and r["Max DD %"] <= GO["max_dd"])
        else "NO-GO"
        for _, r in table.iterrows()]
    info = {"universe": universe, "n_universe": len(universe),
            "n_wallets": len(wallets), "wallets": wallets_df,
            "n_events": len(ev), "n_base": len(base_sig), "n_consensus": len(cons_sig),
            "n_layer_b": len(layer_b_sig)}
    return table, info
