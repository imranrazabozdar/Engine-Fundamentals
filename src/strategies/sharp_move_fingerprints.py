"""Forensic event study: pre-ignition fingerprints of sharp 24h-48h moves.

In-sample only. A bar t is eligible if its forward window (bars t+1..t+12) closes before
SPLIT, so no holdout data is used.

Sharp Rally at bar t : some close in bars t+6..t+12 is >= +4.0 ATR(t) above close(t),
                       and no low in t+1..t+k breached close(t) - 1.5 ATR(t) before/at that k.
Sharp Crash at bar t : mirror image (-4.0 ATR, no high breach of close(t) + 1.5 ATR).

Labels for precision/recall use every eligible flagged bar. Deduplication (one event per
coin and direction per 48h) is applied only to the printed and saved event catalog.

Fingerprints (all computed from information at bar t's close):
  Compression  : ATR14/ATR50 < 0.8 ; Bollinger width(20) in bottom 20% of trailing 60d
  EMA pinch    : (max - min of EMA9, EMA20, EMA50) / close < 1.0%
  Funding      : trailing 8h and 24h cumulative funding in top/bottom 10% of trailing 30d
  Sweep        : bar t or t-1 wicked below rolling_12_low (bullish) or above rolling_12_high (bearish)
  Momentum     : RSI(14) < 35 or > 65 ; Volume / SMA20(Volume) > 1.5

Run from the repo root:
    python3 src/strategies/sharp_move_fingerprints.py
"""
from __future__ import annotations

import sqlite3
import sys
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from precursor_reverse_engineer import (  # noqa: E402
    DB, OUT, SPLIT_MS, H4, load, universe)

FWD_MIN, FWD_MAX = 6, 12
ATR_MOVE = 4.0
ATR_BREACH = 1.5
DEDUPE_BARS = 12          # 48h
TOP_N = 15
MIN_SUPPORT = 30          # flagged eligible bars needed to rank a combo


def add_extras(c: pd.DataFrame) -> pd.DataFrame:
    c = c.copy()
    c["ema9"] = c["c"].ewm(span=9, adjust=False).mean()
    mid = c["c"].rolling(20).mean()
    sd = c["c"].rolling(20).std()
    c["bb_w"] = (4 * sd) / mid
    c["bb_pct"] = c["bb_w"].rolling(360, min_periods=120).rank(pct=True)
    emas = c[["ema9", "ema20", "ema50"]]
    c["pinch"] = (emas.max(axis=1) - emas.min(axis=1)) / c["c"]
    hi_prev = c["h"].shift(1).rolling(12).max()
    lo_prev = c["l"].shift(1).rolling(12).min()
    bull_wick = (c["l"] < lo_prev).astype(int)
    bear_wick = (c["h"] > hi_prev).astype(int)
    c["bull_sweep"] = (bull_wick | bull_wick.shift(1, fill_value=0)).astype(int)
    c["bear_sweep"] = (bear_wick | bear_wick.shift(1, fill_value=0)).astype(int)
    return c


def forward_flags(c: pd.DataFrame) -> pd.DataFrame:
    """Sharp rally/crash flags and move size over bars t+6..t+12, with the breach rule."""
    n = len(c)
    h, l, cl = c["h"].to_numpy(), c["l"].to_numpy(), c["c"].to_numpy()
    atr = c["atr14"].to_numpy()
    run_min = np.full(n, np.inf)
    run_max = np.full(n, -np.inf)
    rally = np.zeros(n, bool)
    crash = np.zeros(n, bool)
    best_up = np.full(n, -np.inf)
    best_dn = np.full(n, np.inf)
    for k in range(1, FWD_MAX + 1):
        idx = np.arange(n) + k
        valid = idx < n
        vi = np.where(valid, idx, 0)
        lo_k = np.where(valid, l[vi], np.inf)
        hi_k = np.where(valid, h[vi], -np.inf)
        run_min = np.minimum(run_min, lo_k)
        run_max = np.maximum(run_max, hi_k)
        if k < FWD_MIN:
            continue
        up = np.where(valid & np.isfinite(atr), (cl[vi] - cl) / atr, -np.inf)
        dn = np.where(valid & np.isfinite(atr), (cl[vi] - cl) / atr, np.inf)
        best_up = np.maximum(best_up, up)
        best_dn = np.minimum(best_dn, dn)
        rally |= (up >= ATR_MOVE) & (run_min > cl - ATR_BREACH * atr)
        crash |= (dn <= -ATR_MOVE) & (run_max < cl + ATR_BREACH * atr)
    horizon_ok = (np.arange(n) + FWD_MAX < n)
    horizon_end = np.full(n, np.iinfo(np.int64).max, dtype=np.int64)
    t = c["t"].to_numpy(dtype=np.int64)
    horizon_end[horizon_ok] = t[np.arange(n)[horizon_ok] + FWD_MAX] + H4
    eligible = horizon_ok & (horizon_end <= SPLIT_MS) & np.isfinite(atr) & (atr > 0)
    out = pd.DataFrame({
        "rally": rally & eligible, "crash": crash & eligible, "eligible": eligible,
        "rally_move_atr": best_up, "crash_move_atr": best_dn,
    }, index=c.index)
    return out


def dedupe(events: pd.DataFrame, flag_col: str) -> pd.DataFrame:
    """Keep the first flagged bar per coin; skip flags within DEDUPE_BARS bars of the last kept."""
    kept = []
    for coin, g in events.groupby("coin"):
        last = -10**9
        for r in g.sort_values("bar").itertuples(index=False):
            if r.bar - last >= DEDUPE_BARS:
                kept.append(r._asdict())
                last = r.bar
    return pd.DataFrame(kept)


FP_RALLY = {  # fingerprint -> (condition_fn, label)
    "Compression ATR ratio < 0.8": lambda d: d["atr_ratio"] < 0.8,
    "Bollinger width bottom 20% (60d)": lambda d: d["bb_pct"] <= 0.20,
    "EMA pinch < 1%": lambda d: d["pinch"] < 0.01,
    "Crowded shorts: fund8 30d pct <= 0.10": lambda d: d["fund8_pct"] <= 0.10,
    "Crowded shorts: fund24 30d pct <= 0.10": lambda d: d["fund24_pct"] <= 0.10,
    "Bullish sweep (t or t-1)": lambda d: d["bull_sweep"] == 1,
    "RSI < 35 (oversold)": lambda d: d["rsi"] < 35,
    "Volume spike > 1.5x SMA20": lambda d: d["volr"] > 1.5,
}
FP_CRASH = {
    "Compression ATR ratio < 0.8": lambda d: d["atr_ratio"] < 0.8,
    "Bollinger width bottom 20% (60d)": lambda d: d["bb_pct"] <= 0.20,
    "EMA pinch < 1%": lambda d: d["pinch"] < 0.01,
    "Crowded longs: fund8 30d pct >= 0.90": lambda d: d["fund8_pct"] >= 0.90,
    "Crowded longs: fund24 30d pct >= 0.90": lambda d: d["fund24_pct"] >= 0.90,
    "Bearish sweep (t or t-1)": lambda d: d["bear_sweep"] == 1,
    "RSI > 65 (overbought)": lambda d: d["rsi"] > 65,
    "Volume spike > 1.5x SMA20": lambda d: d["volr"] > 1.5,
}


def lift_table(df: pd.DataFrame, target: str, fps: dict, direction: str) -> pd.DataFrame:
    """Recall, precision and lift for singles and all pairs over eligible bars."""
    base_mask = df["eligible"]
    y = df[target].astype(bool) & base_mask
    base_rate = y.sum() / base_mask.sum()
    flags = {name: (fn(df).fillna(False).astype(bool) & base_mask) for name, fn in fps.items()}
    rows = []

    def add(names, mask):
        n_flag = int(mask.sum())
        hits = int((mask & y).sum())
        prec = hits / n_flag if n_flag else np.nan
        rows.append({"direction": direction, "fingerprint": " + ".join(names),
                     "flagged_bars": n_flag, "sharp_hits": hits,
                     "recall": hits / int(y.sum()) if y.sum() else np.nan,
                     "precision": prec, "baseline_rate": base_rate,
                     "lift": prec / base_rate if base_rate else np.nan})

    for name, m in flags.items():
        add([name], m)
    for a, b in combinations(flags, 2):
        add([a, b], flags[a] & flags[b])
    out = pd.DataFrame(rows)
    return out


def main():
    coins = universe()
    conn = sqlite3.connect(DB)
    frames = []
    for coin in coins:
        c = add_extras(load(conn, coin))
        ff = forward_flags(c)
        c = pd.concat([c, ff], axis=1)
        c["coin"] = coin
        c["bar"] = np.arange(len(c))
        frames.append(c)
    conn.close()
    all_bars = pd.concat(frames, ignore_index=True)
    eligible_bars = all_bars[all_bars["eligible"]].copy()
    print(f"Universe ({len(coins)}): {coins}")
    print(f"Eligible in-sample bars (forward window closes before split): {len(eligible_bars)}")
    print(f"Sharp rally bars: {int(eligible_bars['rally'].sum())} | "
          f"Sharp crash bars: {int(eligible_bars['crash'].sum())}")

    # ---- Step 1: deduplicated event catalog
    catalog = []
    for direction, flag in [("RALLY", "rally"), ("CRASH", "crash")]:
        ev = eligible_bars[eligible_bars[flag]][["coin", "bar", "t", "c",
                                                 "rally_move_atr" if flag == "rally" else "crash_move_atr",
                                                 "atr14", "atr_ratio", "bb_pct", "pinch",
                                                 "fund8", "fund8_pct", "fund24", "fund24_pct",
                                                 "bull_sweep", "bear_sweep", "rsi", "volr"]].copy()
        ev = ev.rename(columns={"c": "close", flag + "_move_atr": "move_atr"})
        ev["move_atr"] = ev["move_atr"].abs()
        kept = dedupe(ev, flag)
        kept["direction"] = direction
        catalog.append(kept)
    catalog = pd.concat(catalog, ignore_index=True)
    catalog["timestamp_utc"] = pd.to_datetime(catalog["t"], unit="ms", utc=True)
    catalog["move_pct"] = catalog["move_atr"] * catalog["atr14"] / catalog["close"] * 100

    # ---- Step 2: top 15 tables with pre-ignition fingerprints (bar t = last closed bar before the move)
    pd.set_option("display.width", 260)
    cols = ["coin", "timestamp_utc", "move_pct", "move_atr", "atr_ratio", "bb_pct",
            "pinch", "fund8", "fund8_pct", "fund24", "fund24_pct", "bull_sweep",
            "bear_sweep", "rsi", "volr"]
    rename = {"coin": "Coin", "timestamp_utc": "Timestamp (UTC)", "move_pct": "Move %",
              "move_atr": "Move ATR", "atr_ratio": "ATR14/ATR50", "bb_pct": "BB width pct (60d)",
              "pinch": "EMA pinch %", "fund8": "Fund8h", "fund8_pct": "Fund8h pct (30d)",
              "fund24": "Fund24h", "fund24_pct": "Fund24h pct (30d)",
              "bull_sweep": "Bull sweep t/t-1", "bear_sweep": "Bear sweep t/t-1",
              "rsi": "RSI14", "volr": "Vol/SMA20"}
    fmt = catalog.copy()
    fmt["pinch"] = fmt["pinch"] * 100
    fmt["fund8"] = fmt["fund8"] * 100
    fmt["fund24"] = fmt["fund24"] * 100
    for name, label, asc in [("RALLY", "Top 15 Sharp Rallies", False),
                             ("CRASH", "Top 15 Sharp Crashes", False)]:
        sub = fmt[fmt["direction"] == name].sort_values("move_atr", ascending=False).head(TOP_N)
        print(f"\n=== {label} (pre-ignition bar t) ===")
        view = sub[cols].assign(timestamp_utc=sub["timestamp_utc"].dt.strftime("%Y-%m-%d %H:%M"))
        print(view.rename(columns=rename).round(3).to_string(index=False))

    # ---- Step 3: base rates, recall, precision, lift
    lifts = []
    for target, fps, direction in [("rally", FP_RALLY, "RALLY"), ("crash", FP_CRASH, "CRASH")]:
        lt = lift_table(eligible_bars, target, fps, direction)
        lifts.append(lt)
    lifts = pd.concat(lifts, ignore_index=True)
    lifts = lifts[lifts["flagged_bars"] >= MIN_SUPPORT]

    for direction in ["RALLY", "CRASH"]:
        sub = lifts[lifts["direction"] == direction]
        base = sub["baseline_rate"].iloc[0] if len(sub) else float("nan")
        print(f"\n=== {direction}: baseline sharp-move rate per eligible bar = {base:.4f} ===")
        singles = sub[~sub["fingerprint"].str.contains(r" \+ ")]
        pairs = sub[sub["fingerprint"].str.contains(r" \+ ")]
        print("\nSingle fingerprints:")
        print(singles.sort_values("lift", ascending=False)[
            ["fingerprint", "flagged_bars", "sharp_hits", "recall", "precision", "lift"]]
            .round(4).to_string(index=False))
        print(f"\nTop 15 two-factor combinations (min {MIN_SUPPORT} flagged bars):")
        print(pairs.sort_values("lift", ascending=False).head(15)[
            ["fingerprint", "flagged_bars", "sharp_hits", "recall", "precision", "lift"]]
            .round(4).to_string(index=False))

    # ---- Save
    OUT.mkdir(parents=True, exist_ok=True)
    lifts.to_csv(OUT / "sharp_move_fingerprints.csv", index=False)
    catalog_out = catalog.drop(columns=["t"])
    catalog_out.to_csv(OUT / "sharp_move_events.csv", index=False)
    print(f"\nSaved fingerprint lift table: {OUT / 'sharp_move_fingerprints.csv'}")
    print(f"Saved event catalog ({len(catalog_out)} deduplicated events): "
          f"{OUT / 'sharp_move_events.csv'}")


if __name__ == "__main__":
    main()
