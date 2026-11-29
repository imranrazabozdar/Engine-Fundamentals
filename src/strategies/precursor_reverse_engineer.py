"""Precursor reverse-engineering and strict out-of-sample validation.

Part 1 (in-sample only, bars whose label horizon ends before SPLIT):
    Label swing impulses, compare precursor features against non-impulse bars, and
    print a lift table with Mann-Whitney p-values and Fisher exact p-values.

Part 2 (out-of-sample, entries from SPLIT to the last candle):
    Test (H) the crowded-funding + 4H liquidity-sweep reversal hypothesis, and (D) the
    AND of the significant Part-1 conditions per direction. Triple-barrier exits:
    SL 1.5x ATR, TP 3.0x ATR, 72h max hold, entry at next 4H open, 0.07% fee + 0.05%
    slippage + actual funding paid/received over the hold.

Run from the repo root:
    python3 src/strategies/precursor_reverse_engineer.py

Conventions and assumptions:
- A 4H candle's stored timestamp is its open time T; it closes at C = T + 4h.
  Features use only information up to C. Entry is the open of the next candle (C).
- Rolling references (12-bar high/low, 30-day funding percentile) use only past bars.
- Triple barrier: SL is checked before TP inside one candle (conservative).
- At most one open position per coin at a time (signals during an open trade are skipped).
- Max drawdown uses 1% risk per trade, compounded in entry order.
- Wilson lower bound is on the win rate (net PnL > 0).
"""
from __future__ import annotations

import math
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.stats import fisher_exact, mannwhitneyu

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "data" / "smartmoney.sqlite"
OUT = ROOT / "data" / "output"

SPLIT_MS = int(pd.Timestamp("2026-03-24", tz="UTC").timestamp() * 1000)
H1, H4 = 3_600_000, 14_400_000
MIN_VOLUME = 15_000_000
HORIZON = 18            # 72h in 4H bars
SL_MULT, TP_MULT = 1.5, 3.0
COST = 0.0012           # 0.07% fee + 0.05% slippage, round trip
ROLL_WIN = 12           # bars for liquidity-sweep references
PCT_WIN = 180           # 30 days of 4H bars for funding percentiles
MIN_COND_N = 20
ALPHA = 0.05
MIN_LIFT = 1.2
GO = {"trades": 80, "pf": 1.30, "wilson_lb": 0.40, "max_dd": 20.0}


# ------------------------------------------------------------ data
def universe() -> list[str]:
    df = pd.read_csv(OUT / "universe_24h_volume.csv")
    return df[df["vol24h"] >= MIN_VOLUME].sort_values("vol24h", ascending=False)["coin"].tolist()


def load(conn, coin: str) -> pd.DataFrame:
    c = pd.read_sql_query(
        "SELECT t,o,h,l,c,v FROM candles WHERE coin=? AND interval='4h' ORDER BY t",
        conn, params=(coin,))
    f = pd.read_sql_query("SELECT time, rate FROM funding WHERE coin=? ORDER BY time",
                          conn, params=(coin,))
    return features(c, f)


def wilder(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1 / n, adjust=False).mean()


def features(c: pd.DataFrame, f: pd.DataFrame) -> pd.DataFrame:
    c = c.reset_index(drop=True).copy()
    prev_close = c["c"].shift(1)
    tr = pd.concat([c["h"] - c["l"], (c["h"] - prev_close).abs(),
                    (c["l"] - prev_close).abs()], axis=1).max(axis=1)
    c["atr14"] = wilder(tr, 14)
    c["atr50"] = wilder(tr, 50)
    c["atr_ratio"] = c["atr14"] / c["atr50"]
    c["ema20"] = c["c"].ewm(span=20, adjust=False).mean()
    c["ema50"] = c["c"].ewm(span=50, adjust=False).mean()
    c["ema_spread"] = (c["ema20"] - c["ema50"]) / c["ema50"]
    delta = c["c"].diff()
    gain = wilder(delta.clip(lower=0), 14)
    loss = wilder((-delta).clip(lower=0), 14)
    c["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    c["volr"] = c["v"] / c["v"].rolling(20).mean()
    hi_prev = c["h"].shift(1).rolling(ROLL_WIN).max()
    lo_prev = c["l"].shift(1).rolling(ROLL_WIN).min()
    c["bull_reclaim"] = ((c["l"] < lo_prev) & (c["c"] > lo_prev)).astype(int)
    c["bear_reject"] = ((c["h"] > hi_prev) & (c["c"] < hi_prev)).astype(int)

    # Funding over the 8h and 24h that end at bar close C = T + 4h, using (C-w, C].
    ft = f["time"].to_numpy(dtype=np.int64)
    cum = np.concatenate([[0.0], np.cumsum(f["rate"].to_numpy(dtype=float))])
    close_t = c["t"].to_numpy(dtype=np.int64) + H4
    for w, name in [(8, "fund8"), (24, "fund24")]:
        lo = np.searchsorted(ft, close_t - w * H1, side="right")
        hi = np.searchsorted(ft, close_t, side="right")
        c[name] = cum[hi] - cum[lo]
        c[f"{name}_pct"] = c[name].rolling(PCT_WIN).rank(pct=True)
    return c


def label_impulses(c: pd.DataFrame) -> pd.DataFrame:
    """Forward-label each bar i: entry = open of i+1, barriers from ATR(i).

    long_imp  = +3 ATR hit before -1.5 ATR within HORIZON bars
    short_imp = -3 ATR hit before +1.5 ATR within HORIZON bars
    horizon_end_t = open time of the last bar in the label window (for purging).
    """
    n = len(c)
    o, h, l, atr = c["o"].to_numpy(), c["h"].to_numpy(), c["l"].to_numpy(), c["atr14"].to_numpy()
    long_imp = np.zeros(n, dtype=int)
    short_imp = np.zeros(n, dtype=int)
    valid = np.zeros(n, dtype=bool)
    for i in range(n - HORIZON - 1):
        a = atr[i]
        if not np.isfinite(a) or a <= 0:
            continue
        valid[i] = True
        e = o[i + 1]
        lt, st = e + TP_MULT * a, e - SL_MULT * a       # long: TP up, SL down
        sh_tp, sh_sl = e - TP_MULT * a, e + SL_MULT * a  # short: TP down, SL up
        for j in range(i + 1, i + 1 + HORIZON):
            if h[j] >= lt and l[j] <= st:   # both in one bar: SL first
                break
            if h[j] >= lt:
                long_imp[i] = 1
                break
            if l[j] <= st:
                break
        for j in range(i + 1, i + 1 + HORIZON):
            if l[j] <= sh_tp and h[j] >= sh_sl:
                break
            if l[j] <= sh_tp:
                short_imp[i] = 1
                break
            if h[j] >= sh_sl:
                break
    c = c.assign(long_imp=long_imp, short_imp=short_imp, valid=valid)
    last_idx = np.arange(n) + HORIZON
    c["horizon_end_t"] = np.where(last_idx < n, c["t"].to_numpy()[np.minimum(last_idx, n - 1)], np.nan)
    return c


# ------------------------------------------------------------ conditions
def conditions(direction: int) -> dict[str, pd.Series]:
    """Binary precursor conditions, mirrored by direction. Returns functions of the frame."""
    def build(df):
        if direction == 1:
            return {
                "bullish reclaim (sweep low, close above)": df["bull_reclaim"] == 1,
                "crowded shorts: fund24 pct <= 0.10": df["fund24_pct"] <= 0.10,
                "crowded shorts: fund8 pct <= 0.10": df["fund8_pct"] <= 0.10,
                "squeeze: ATR14/ATR50 < 0.8": df["atr_ratio"] < 0.8,
                "trend: EMA20 < EMA50 (pullback)": df["ema_spread"] < 0,
                "oversold: RSI < 35": df["rsi"] < 35,
                "volume spike: vol/SMA20 > 1.5": df["volr"] > 1.5,
            }
        return {
            "bearish rejection (sweep high, close below)": df["bear_reject"] == 1,
            "crowded longs: fund24 pct >= 0.90": df["fund24_pct"] >= 0.90,
            "crowded longs: fund8 pct >= 0.90": df["fund8_pct"] >= 0.90,
            "squeeze: ATR14/ATR50 < 0.8": df["atr_ratio"] < 0.8,
            "trend: EMA20 > EMA50 (pullback)": df["ema_spread"] > 0,
            "overbought: RSI > 65": df["rsi"] > 65,
            "volume spike: vol/SMA20 > 1.5": df["volr"] > 1.5,
        }
    return build


CONT = ["atr_ratio", "fund8", "fund24", "fund8_pct", "fund24_pct", "ema_spread", "rsi", "volr"]


def precursor_table(frames: list[pd.DataFrame], direction: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Lift table for one direction, in-sample bars only."""
    df = pd.concat(frames, ignore_index=True)
    key = "long_imp" if direction == 1 else "short_imp"
    df = df[df["valid"] & (df["horizon_end_t"] + H4 <= SPLIT_MS)].dropna(subset=CONT)
    imp = df[key] == 1
    n_imp, n_all = int(imp.sum()), len(df)
    base = n_imp / n_all if n_all else float("nan")

    cont_rows = []
    for col in CONT:
        a, b = df.loc[imp, col], df.loc[~imp, col]
        p = mannwhitneyu(a, b, alternative="two-sided").pvalue if len(a) and len(b) else np.nan
        cont_rows.append({"feature": col, "impulse_mean": a.mean(), "impulse_median": a.median(),
                          "nonimp_mean": b.mean(), "nonimp_median": b.median(), "MWU_p": p})
    cont = pd.DataFrame(cont_rows)

    bin_rows = []
    for name, mask in conditions(direction)(df).items():
        mask = mask.fillna(False).astype(bool)
        n_cond = int(mask.sum())
        k = int((mask & imp).sum())
        p_imp_given = k / n_cond if n_cond else float("nan")
        lift = p_imp_given / base if base else float("nan")
        table = [[k, n_cond - k], [n_imp - k, (n_all - n_cond) - (n_imp - k)]]
        p = fisher_exact(table)[1] if n_cond else np.nan
        bin_rows.append({"condition": name, "n_cond": n_cond, "impulses_with_cond": k,
                         "P(imp|cond)": p_imp_given, "P(imp|~cond)":
                         ((n_imp - k) / (n_all - n_cond)) if n_all - n_cond else np.nan,
                         "lift": lift, "fisher_p": p,
                         "significant": bool(n_cond >= MIN_COND_N and lift >= MIN_LIFT
                                             and pd.notna(p) and p < ALPHA)})
    binary = pd.DataFrame(bin_rows)
    binary.attrs["base_rate"] = base
    binary.attrs["n_all"] = n_all
    binary.attrs["n_imp"] = n_imp
    return cont, binary


def print_lift(direction: int, cont: pd.DataFrame, binary: pd.DataFrame) -> None:
    name = "LONG" if direction == 1 else "SHORT"
    print(f"\n=== Part 1 precursor lift table: {name} impulses ===")
    print(f"in-sample bars: {binary.attrs['n_all']}  impulses: {binary.attrs['n_imp']}  "
          f"base rate: {binary.attrs['base_rate']:.3f}")
    pd.set_option("display.width", 220)
    print("\nContinuous features (impulse vs non-impulse):")
    print(cont.round(4).to_string(index=False))
    print("\nBinary conditions (lift = P(impulse | cond) / P(impulse)):")
    print(binary.round(4).to_string(index=False))


# ------------------------------------------------------------ backtest
def funding_sum(times, cum, t0, t1) -> float:
    lo = np.searchsorted(times, t0, side="left")
    hi = np.searchsorted(times, t1, side="right")
    return float(cum[hi] - cum[lo])


def backtest(frames: dict[str, pd.DataFrame], funding: dict, signals: pd.DataFrame) -> pd.DataFrame:
    """Sequential per-coin triple-barrier trades. signals: coin, i, dir (signal bar index)."""
    trades = []
    for coin, sig in signals.groupby("coin"):
        c = frames[coin]
        ft, fc = funding[coin]
        o, h, l, cl, atr = (c["o"].to_numpy(), c["h"].to_numpy(), c["l"].to_numpy(),
                            c["c"].to_numpy(), c["atr14"].to_numpy())
        t_arr = c["t"].to_numpy()
        busy_until = -1
        for r in sig.sort_values("i").itertuples(index=False):
            i, d = int(r.i), int(r.dir)
            e_idx = i + 1
            if e_idx <= busy_until or e_idx >= len(c) or not np.isfinite(atr[i]):
                continue
            a = atr[i]
            entry = o[e_idx]
            sl = entry - d * SL_MULT * a
            tp = entry + d * TP_MULT * a
            last = min(e_idx + HORIZON - 1, len(c) - 1)
            exit_px, exit_j, reason = cl[last], last, "timeout"
            for j in range(e_idx, last + 1):
                hi_, lo_, op = h[j], l[j], o[j]
                if d == 1:
                    hit_sl, hit_tp = lo_ <= sl, hi_ >= tp
                else:
                    hit_sl, hit_tp = hi_ >= sl, lo_ <= tp
                if hit_sl:
                    exit_px = op if ((d == 1 and op <= sl) or (d == -1 and op >= sl)) else sl
                    exit_j, reason = j, "SL"
                    break
                if hit_tp:
                    exit_px = op if ((d == 1 and op >= tp) or (d == -1 and op <= tp)) else tp
                    exit_j, reason = j, "TP"
                    break
            busy_until = exit_j
            t_entry, t_exit = int(t_arr[e_idx]), int(t_arr[exit_j]) + H4
            gross = d * (exit_px - entry) / entry
            fund = -d * funding_sum(ft, fc, t_entry, t_exit - 1)
            net = gross - COST + fund
            R = net / (SL_MULT * a / entry)
            trades.append({"coin": coin, "dir": d, "t_entry": t_entry, "t_exit": t_exit,
                           "reason": reason, "net": net, "R": R})
    return pd.DataFrame(trades)


def wilson_lower(wins: int, n: int, z: float = 1.96) -> float:
    if n == 0:
        return float("nan")
    p = wins / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre - margin) / denom


def summarize(tr: pd.DataFrame) -> dict:
    if tr.empty:
        return {"trades": 0, "pf": np.nan, "win": np.nan, "wlb": np.nan, "exp": np.nan, "dd": np.nan}
    tr = tr.sort_values("t_entry")
    net = tr["net"].to_numpy()
    wins = int((net > 0).sum())
    gl = abs(net[net < 0].sum())
    pf = net[net > 0].sum() / gl if gl > 0 else float("inf")
    eq = np.cumprod(1 + 0.01 * tr["R"].to_numpy())
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = float(((peak - eq) / peak).max() * 100)
    return {"trades": len(tr), "pf": pf, "win": wins / len(tr), "wlb": wilson_lower(wins, len(tr)),
            "exp": float(tr["R"].mean()), "dd": dd}


def signals_from(frames: dict[str, pd.DataFrame], rule_fn) -> pd.DataFrame:
    rows = []
    for coin, c in frames.items():
        for d in (1, -1):
            mask = rule_fn(c, d)
            idx = np.where(mask.to_numpy())[0]
            rows += [{"coin": coin, "i": int(i), "dir": d} for i in idx]
    return pd.DataFrame(rows, columns=["coin", "i", "dir"])


def hypothesis_rule(c: pd.DataFrame, d: int) -> pd.Series:
    """H: crowded funding + 4H liquidity sweep reversal."""
    if d == 1:
        return (c["bull_reclaim"] == 1) & (c["fund24_pct"] <= 0.10) & c["valid"].astype(bool)
    return (c["bear_reject"] == 1) & (c["fund24_pct"] >= 0.90) & c["valid"].astype(bool)


def discovered_rule_factory(selected: dict[int, list[str]]):
    def rule(c: pd.DataFrame, d: int) -> pd.Series:
        conds = conditions(d)(c)
        names = selected.get(d, [])
        if not names:
            return pd.Series(False, index=c.index)
        mask = pd.Series(True, index=c.index)
        for n in names:
            mask &= conds[n].fillna(False).astype(bool)
        return mask & c["valid"].astype(bool)
    return rule


def select_rules(binary_by_dir: dict[int, pd.DataFrame], top_k: int = 3) -> dict[int, list[str]]:
    sel = {}
    for d, b in binary_by_dir.items():
        s = b[b["significant"]].sort_values("lift", ascending=False)
        sel[d] = s["condition"].head(top_k).tolist()
    return sel


def main():
    coins = universe()
    conn = sqlite3.connect(DB)
    frames = {}
    for coin in coins:
        c = load(conn, coin)
        frames[coin] = label_impulses(c)
    funding = {}
    for coin in coins:
        f = pd.read_sql_query("SELECT time, rate FROM funding WHERE coin=? ORDER BY time",
                              conn, params=(coin,))
        funding[coin] = (f["time"].to_numpy(dtype=np.int64),
                         np.concatenate([[0.0], np.cumsum(f["rate"].to_numpy(dtype=float))]))
    conn.close()
    print(f"Universe ({len(coins)}): {coins}")
    print(f"Split: {pd.to_datetime(SPLIT_MS, unit='ms')} UTC")

    # ---- Part 1
    binary_by_dir, cont_by_dir = {}, {}
    for d in (1, -1):
        cont, binary = precursor_table(list(frames.values()), d)
        cont_by_dir[d], binary_by_dir[d] = cont, binary
        print_lift(d, cont, binary)
    selected = select_rules(binary_by_dir)
    print("\nSignificant conditions selected for Part 2 (lift >= 1.2, Fisher p < 0.05, n >= 20):")
    for d, names in selected.items():
        print(f"  {'LONG' if d == 1 else 'SHORT'}: {names if names else 'none'}")

    # ---- Part 2
    disc_rule = discovered_rule_factory(selected)
    strategies = {
        "H long (crowded shorts + bullish reclaim)": (hypothesis_rule, [1]),
        "H short (crowded longs + bearish rejection)": (hypothesis_rule, [-1]),
        "H both sides": (hypothesis_rule, [1, -1]),
        "D long (Part-1 rule)": (disc_rule, [1]),
        "D short (Part-1 rule)": (disc_rule, [-1]),
        "D both sides": (disc_rule, [1, -1]),
    }
    rows = []
    for name, (rule, dirs) in strategies.items():
        def wrapped(c, d, rule=rule, dirs=dirs):
            return rule(c, d) if d in dirs else pd.Series(False, index=c.index)
        sig = signals_from(frames, wrapped)
        tr = backtest(frames, funding, sig) if len(sig) else pd.DataFrame()
        if tr.empty:
            ins, oos = summarize(tr), summarize(tr)
        else:
            ins = summarize(tr[tr["t_exit"] < SPLIT_MS])
            oos = summarize(tr[tr["t_entry"] >= SPLIT_MS])
        go = (oos["trades"] >= GO["trades"] and oos["pf"] >= GO["pf"]
              and oos["wlb"] > GO["wilson_lb"] and oos["dd"] <= GO["max_dd"])
        rows.append({"Strategy": name, "IS Trades": ins["trades"], "IS PF": ins["pf"],
                     "OOS Trades": oos["trades"], "Win Rate": oos["win"],
                     "Wilson 95% LB": oos["wlb"], "OOS Net PF": oos["pf"],
                     "Expectancy (R)": oos["exp"], "Max DD %": oos["dd"],
                     "GO": "GO" if go else "NO-GO"})
    result = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    result.to_csv(OUT / "phase3_precursor_oos.csv", index=False)
    print("\n=== Part 2 out-of-sample validation (2026-03-24 to 2026-11-29) ===")
    print(f"GO gate: >= {GO['trades']} OOS trades, PF >= {GO['pf']}, "
          f"Wilson LB > {GO['wilson_lb'] * 100:.0f}%, Max DD <= {GO['max_dd']}%")
    pd.set_option("display.width", 240)
    print(result.round(3).to_string(index=False))


if __name__ == "__main__":
    main()
