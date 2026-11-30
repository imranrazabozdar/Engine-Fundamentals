"""Phase 5: directional breakout confirmation on the coil fingerprint.

Setup (closed bar t, both sides):
    ATR14/ATR50 < 0.8  and  (max(EMA9,EMA20,EMA50) - min(EMA9,EMA20,EMA50)) / close < 1%

Trigger (bar t):
    Long : close > prior 6-bar high  and  volume > 1.2 x SMA20(volume)
    Short: close < prior 6-bar low   and  volume > 1.2 x SMA20(volume)

Variants (un-tuned):
    A  both sides
    B  A, longs only if close > EMA200 (4H), shorts only if close < EMA200 (4H)
    C  short side of A, only if trailing 8h cumulative funding > +0.015%

Backtest: shared triple-barrier engine from precursor_reverse_engineer.py
(SL 1.5x ATR, TP 3.0x ATR, 72h max hold, entry at next 4H open, 0.07% fee +
0.05% slippage + actual funding). Entries are sequential per coin.

Data: 10 coins (ZEC excluded: funding history missing). Train: entries before
2026-03-24, Test: 2026-03-24 to 2026-11-29.

Run from the repo root:
    python3 src/strategies/coil_breakout_phase5.py
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from precursor_reverse_engineer import (  # noqa: E402
    DB, GO, OUT, SPLIT_MS, backtest, load, summarize, universe)

EXCLUDE = {"ZEC"}
SETUP_ATR_RATIO = 0.8
SETUP_PINCH = 0.01
BREAK_LOOKBACK = 6
VOL_MULT = 1.2
C_FUNDING_8H = 0.00015   # +0.015% over 8 hourly settlements


def prepare(c: pd.DataFrame) -> pd.DataFrame:
    c = c.copy()
    emas = pd.DataFrame({
        "e9": c["c"].ewm(span=9, adjust=False).mean(),
        "e20": c["ema20"],
        "e50": c["ema50"],
    })
    c["pinch"] = (emas.max(axis=1) - emas.min(axis=1)) / c["c"]
    c["ema200"] = c["c"].ewm(span=200, adjust=False).mean()
    c["setup"] = (c["atr_ratio"] < SETUP_ATR_RATIO) & (c["pinch"] < SETUP_PINCH)
    prior_hi = c["h"].rolling(BREAK_LOOKBACK).max().shift(1)
    prior_lo = c["l"].rolling(BREAK_LOOKBACK).min().shift(1)
    vol_ok = c["v"] > VOL_MULT * c["v"].rolling(20).mean()
    c["long_trig"] = c["setup"] & (c["c"] > prior_hi) & vol_ok
    c["short_trig"] = c["setup"] & (c["c"] < prior_lo) & vol_ok
    return c


def variant_signals(frames: dict[str, pd.DataFrame], variant: str) -> pd.DataFrame:
    rows = []
    for coin, c in frames.items():
        valid = c["atr14"].notna() & c["atr50"].notna() & c["ema200"].notna()
        long_ok = c["long_trig"] & valid
        short_ok = c["short_trig"] & valid
        if variant == "A":
            pass
        elif variant == "B":
            long_ok = long_ok & (c["c"] > c["ema200"])
            short_ok = short_ok & (c["c"] < c["ema200"])
        elif variant == "C":
            long_ok = pd.Series(False, index=c.index)
            short_ok = short_ok & (c["fund8"] > C_FUNDING_8H)
        else:
            raise ValueError(variant)
        for d, mask in [(1, long_ok), (-1, short_ok)]:
            for i in np.where(mask.to_numpy())[0]:
                rows.append({"coin": coin, "i": int(i), "dir": d})
    return pd.DataFrame(rows, columns=["coin", "i", "dir"])


def load_all():
    coins = [c for c in universe() if c not in EXCLUDE]
    conn = sqlite3.connect(DB)
    frames = {c: prepare(load(conn, c)) for c in coins}
    funding = {}
    for c in coins:
        f = pd.read_sql_query("SELECT time, rate FROM funding WHERE coin=? ORDER BY time",
                              conn, params=(c,))
        funding[c] = (f["time"].to_numpy(dtype=np.int64),
                      np.concatenate([[0.0], np.cumsum(f["rate"].to_numpy(dtype=float))]))
    conn.close()
    return coins, frames, funding


def main():
    coins, frames, funding = load_all()
    print(f"Coins ({len(coins)}): {coins}")
    print(f"Train: entries before {pd.to_datetime(SPLIT_MS, unit='ms')} UTC; "
          f"Test: {pd.to_datetime(SPLIT_MS, unit='ms')} to last candle")

    names = {
        "A Pure coil breakout (both sides)": "A",
        "B Coil breakout + EMA200 trend alignment": "B",
        "C Crowded coil short (short side of A, fund8 > +0.015%)": "C",
    }
    rows = []
    for label, key in names.items():
        sig = variant_signals(frames, key)
        tr = backtest(frames, funding, sig) if len(sig) else pd.DataFrame()
        ins = summarize(tr[tr["t_exit"] < SPLIT_MS]) if len(tr) else summarize(pd.DataFrame())
        oos = summarize(tr[tr["t_entry"] >= SPLIT_MS]) if len(tr) else summarize(pd.DataFrame())
        go = (oos["trades"] >= GO["trades"] and oos["pf"] >= GO["pf"]
              and oos["wlb"] > GO["wilson_lb"] and oos["dd"] <= GO["max_dd"])
        rows.append({
            "Variant": label,
            "IS Trades": ins["trades"], "IS Win Rate": ins["win"], "IS Wilson LB": ins["wlb"],
            "IS Net PF": ins["pf"], "IS Expectancy (R)": ins["exp"], "IS Max DD %": ins["dd"],
            "OOS Trades": oos["trades"], "OOS Win Rate": oos["win"],
            "OOS Wilson LB": oos["wlb"], "OOS Net PF": oos["pf"],
            "OOS Expectancy (R)": oos["exp"], "OOS Max DD %": oos["dd"],
            "GO": "GO" if go else "NO-GO"})
    res = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    res.to_csv(OUT / "phase5_coil_breakout.csv", index=False)

    pd.set_option("display.width", 260)
    print(f"\nGO gate (OOS): >= {GO['trades']} trades, PF >= {GO['pf']}, "
          f"Wilson LB > {GO['wilson_lb'] * 100:.0f}%, Max DD <= {GO['max_dd']}%\n")
    for period in ("IS", "OOS"):
        cols = ["Variant", f"{period} Trades", f"{period} Win Rate", f"{period} Wilson LB",
                f"{period} Net PF", f"{period} Expectancy (R)", f"{period} Max DD %"]
        print(f"=== {period} ===")
        print(res[cols].round(3).to_string(index=False))
        print()
    print("=== OOS vs GO gate ===")
    print(res[["Variant", "OOS Trades", "OOS Net PF", "OOS Wilson LB", "OOS Max DD %", "GO"]]
          .round(3).to_string(index=False))


if __name__ == "__main__":
    main()
