"""Structural ablation of the H long rule (no threshold tuning).

Reuses features, backtest and metrics from precursor_reverse_engineer.py so every number
is computed exactly as in Phase 3. Long side only.

Rules (all on the 4H signal bar; entry = next bar open):
  Reference H long : bullish sweep AND fund24 percentile <= 0.10
  Variant 1        : bullish sweep AND RSI(14) < 38                    (no funding term)
  Variant 2        : H long AND close > EMA50                          (uptrend filter)
  Variant 3        : bullish sweep AND ATR14/ATR50 < 0.8               (squeeze + sweep)

Run from the repo root:
    python3 src/strategies/h_long_ablation.py
"""
from __future__ import annotations

import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from precursor_reverse_engineer import (  # noqa: E402
    DB, GO, OUT, SPLIT_MS, backtest, label_impulses, load, signals_from, summarize, universe)


def long_rule(name: str):
    def rule(c: pd.DataFrame, d: int) -> pd.Series:
        if d != 1:
            return pd.Series(False, index=c.index)
        sweep = c["bull_reclaim"] == 1
        valid = c["valid"].astype(bool)
        if name == "reference":
            cond = sweep & (c["fund24_pct"] <= 0.10)
        elif name == "variant_1":
            cond = sweep & (c["rsi"] < 38)
        elif name == "variant_2":
            cond = sweep & (c["fund24_pct"] <= 0.10) & (c["c"] > c["ema50"])
        elif name == "variant_3":
            cond = sweep & (c["atr_ratio"] < 0.8)
        else:
            raise ValueError(name)
        return (cond.fillna(False) & valid).astype(bool)
    return rule


VARIANTS = {
    "Reference H long": "reference",
    "V1 Bullish sweep + RSI<38 (no funding)": "variant_1",
    "V2 H long + close>EMA50 (uptrend)": "variant_2",
    "V3 Squeeze (ATR14/ATR50<0.8) + sweep": "variant_3",
}


def load_all():
    coins = universe()
    conn = sqlite3.connect(DB)
    frames = {c: label_impulses(load(conn, c)) for c in coins}
    funding = {}
    for c in coins:
        f = pd.read_sql_query("SELECT time, rate FROM funding WHERE coin=? ORDER BY time",
                              conn, params=(c,))
        funding[c] = (f["time"].to_numpy(dtype=np.int64),
                      np.concatenate([[0.0], np.cumsum(f["rate"].to_numpy(dtype=float))]))
    conn.close()
    return frames, funding


def main():
    frames, funding = load_all()
    rows = []
    for label, key in VARIANTS.items():
        sig = signals_from(frames, long_rule(key))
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
    res.to_csv(OUT / "h_long_ablation.csv", index=False)

    pd.set_option("display.width", 260)
    print(f"GO gate (OOS): >= {GO['trades']} trades, PF >= {GO['pf']}, "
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
