"""Phase 6: standalone FX / Gold research pipeline.

Instruments: EURUSD=X GBPUSD=X USDJPY=X AUDUSD=X USDCAD=X USDCHF=X NZDUSD=X GC=F

Pipeline:
  1. Download 1H OHLC via yfinance (max ~730 days) into data/forex_research.sqlite.
  2. Drop dead weekend bars (Fri 22:00 UTC up to Sun 22:00 UTC), resample to 4H
     (00/04/08/12/16/20 UTC) and only then compute ATR14/50, EMA9/20/50/200, RSI14.
  3. Strategies, split at 2026-03-24:
       FX-2  4H liquidity-sweep reclaim, 08:00-20:00 UTC signal bars, no COT filter
       FX-3  volatility coil breakout (ATR14/ATR50 < 0.8, pinch threshold), 08:00-20:00 UTC
       FX-4  cross-sectional 7-day volatility-adjusted momentum, daily, long top 2 / short bottom 2
     FX-1 (COT crowded positioning) is NOT run: cftc.gov returns HTTP 403 from this sandbox.
  4. Triple-barrier engine: SL 1.5x ATR, TP 3.0x ATR, 18 bars (72h), entry on next 4H open.
     Friction: 0.015% round trip for FX, 0.03% for Gold. No funding on spot FX / GC=F.

Run from the repo root:
    python3 src/strategies/forex_phase6.py
    python3 src/strategies/forex_phase6.py --refresh     # re-download 1H data
"""
from __future__ import annotations

import argparse
import math
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
DB = DATA / "forex_research.sqlite"
OUT = DATA / "output"

FX = ["EURUSD=X", "GBPUSD=X", "USDJPY=X", "AUDUSD=X", "USDCAD=X", "USDCHF=X", "NZDUSD=X"]
GOLD = "GC=F"
INSTRUMENTS = FX + [GOLD]
FRICTION = {**{s: 0.00015 for s in FX}, GOLD: 0.0003}
COIL_PINCH = {**{s: 0.0035 for s in FX}, GOLD: 0.006}

SPLIT = pd.Timestamp("2026-03-24", tz="UTC")
HORIZON = 18
SL_MULT, TP_MULT = 1.5, 3.0
SESSION_HOURS = (8, 12, 16)        # 4H bars opening 08:00, 12:00, 16:00 UTC (07:00-20:00 window)
MOMENTUM_BARS = 42                 # 7 days of 4H bars
MOMENTUM_HOLD_BARS = 6             # 24h
GO = {"trades": 80, "pf": 1.30, "wilson_lb": 0.40, "max_dd": 20.0}


# ------------------------------------------------------------ storage
def connect() -> sqlite3.Connection:
    DATA.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB)
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bars_1h (
            instrument TEXT NOT NULL, t INTEGER NOT NULL,
            o REAL, h REAL, l REAL, c REAL, v REAL,
            PRIMARY KEY (instrument, t));
        CREATE TABLE IF NOT EXISTS downloads (
            instrument TEXT PRIMARY KEY, fetched_at INTEGER, n_rows INTEGER);
    """)
    return conn


def download_1h(conn: sqlite3.Connection, instruments=INSTRUMENTS) -> None:
    import yfinance as yf
    import time
    for sym in instruments:
        df = yf.download(sym, period="730d", interval="1h", auto_adjust=False,
                         progress=False, threads=False)
        if df is None or df.empty:
            print(f"  {sym}: no data returned")
            continue
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df = df.rename(columns=str.lower)[["open", "high", "low", "close", "volume"]]
        df.index = pd.DatetimeIndex(df.index).tz_convert("UTC")
        df = df[~df.index.duplicated()].dropna(subset=["open", "high", "low", "close"])
        vals = df[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
        rows = [(sym, int(ts.value // 10**6), *map(float, v))
                for ts, v in zip(df.index, vals)]
        conn.execute("DELETE FROM bars_1h WHERE instrument=?", (sym,))
        conn.executemany("INSERT INTO bars_1h VALUES (?,?,?,?,?,?,?)", rows)
        conn.execute("INSERT OR REPLACE INTO downloads VALUES (?,?,?)",
                     (sym, int(time.time()), len(rows)))
        conn.commit()
        print(f"  {sym}: {len(rows)} 1h bars stored "
              f"({df.index.min():%Y-%m-%d} to {df.index.max():%Y-%m-%d})")


def load_1h(conn: sqlite3.Connection, sym: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT t,o,h,l,c,v FROM bars_1h WHERE instrument=? ORDER BY t", conn, params=(sym,))
    df.index = pd.to_datetime(df["t"], unit="ms", utc=True)
    return df.drop(columns="t")


# ------------------------------------------------------------ bars
def is_dead(idx: pd.DatetimeIndex) -> np.ndarray:
    """Fri 22:00 UTC up to (not including) Sun 22:00 UTC."""
    dow, hour = idx.dayofweek, idx.hour
    return ((dow == 4) & (hour >= 22)) | (dow == 5) | ((dow == 6) & (hour < 22))


def to_4h(h1: pd.DataFrame) -> pd.DataFrame:
    live = h1[~is_dead(h1.index)]
    bars = live.resample("4h", origin="epoch", label="left", closed="left").agg(
        {"o": "first", "h": "max", "l": "min", "c": "last", "v": "sum"})
    return bars.dropna(subset=["c"])


def indicators(b: pd.DataFrame) -> pd.DataFrame:
    b = b.copy()
    prev_c = b["c"].shift(1)
    tr = pd.concat([b["h"] - b["l"], (b["h"] - prev_c).abs(), (b["l"] - prev_c).abs()],
                   axis=1).max(axis=1)
    b["atr14"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    b["atr50"] = tr.ewm(alpha=1 / 50, adjust=False).mean()
    b["atr_ratio"] = b["atr14"] / b["atr50"]
    for n in (9, 20, 50, 200):
        b[f"ema{n}"] = b["c"].ewm(span=n, adjust=False).mean()
    emas = b[["ema9", "ema20", "ema50"]]
    b["pinch"] = (emas.max(axis=1) - emas.min(axis=1)) / b["c"]
    delta = b["c"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta).clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    b["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    b["hi12"] = b["h"].shift(1).rolling(12).max()
    b["lo12"] = b["l"].shift(1).rolling(12).min()
    b["hi6"] = b["h"].shift(1).rolling(6).max()
    b["lo6"] = b["l"].shift(1).rolling(6).min()
    b["hour"] = b.index.hour
    return b


# ------------------------------------------------------------ engine
def simulate(b: pd.DataFrame, i: int, d: int, friction: float,
             max_hold: int = HORIZON, sl: float = SL_MULT, tp: float = TP_MULT) -> dict | None:
    """Triple barrier from signal bar i; entry = open of bar i+1."""
    n = len(b)
    if i < 1 or i + 1 >= n:
        return None
    a = b["atr14"].iat[i]
    if not np.isfinite(a) or a <= 0:
        return None
    o, h, l, c = b["o"].to_numpy(), b["h"].to_numpy(), b["l"].to_numpy(), b["c"].to_numpy()
    e_idx = i + 1
    entry = o[e_idx]
    stop = entry - d * sl * a
    target = entry + d * tp * a
    last = min(e_idx + max_hold - 1, n - 1)
    exit_px, exit_j, reason = c[last], last, "timeout"
    for j in range(e_idx, last + 1):
        hit_sl = (l[j] <= stop) if d == 1 else (h[j] >= stop)
        hit_tp = (h[j] >= target) if d == 1 else (l[j] <= target)
        if hit_sl:
            exit_px = o[j] if ((d == 1 and o[j] <= stop) or (d == -1 and o[j] >= stop)) else stop
            exit_j, reason = j, "SL"
            break
        if hit_tp:
            exit_px = o[j] if ((d == 1 and o[j] >= target) or (d == -1 and o[j] <= target)) else target
            exit_j, reason = j, "TP"
            break
    gross = d * (exit_px - entry) / entry
    net = gross - friction
    R = net / (sl * a / entry)
    return {"t_entry": b.index[e_idx], "t_exit": b.index[exit_j], "dir": d, "reason": reason,
            "net": net, "R": R}


def run_barrier(b: pd.DataFrame, sig: pd.Series, d: int, friction: float, inst: str,
                strategy: str) -> list[dict]:
    """sig: boolean Series over bars (signal bar mask). Sequential, one position at a time."""
    trades, busy_until = [], None
    for i in np.where(sig.to_numpy())[0]:
        t_sig = b.index[i]
        if i + 1 >= len(b):
            continue
        if busy_until is not None and b.index[i + 1] <= busy_until:
            continue
        s = simulate(b, int(i), d, friction)
        if s is None:
            continue
        busy_until = s["t_exit"]
        trades.append({**s, "instrument": inst, "strategy": strategy, "t_signal": t_sig})
    return trades


# ------------------------------------------------------------ strategies
def fx2_mask(b: pd.DataFrame) -> tuple[pd.Series, pd.Series]:
    sess = b["hour"].isin(SESSION_HOURS)
    bull = (b["l"] < b["lo12"]) & (b["c"] > b["lo12"]) & sess
    bear = (b["h"] > b["hi12"]) & (b["c"] < b["hi12"]) & sess
    return bull, bear


def fx3_mask(b: pd.DataFrame, pinch_thr: float) -> tuple[pd.Series, pd.Series]:
    sess = b["hour"].isin(SESSION_HOURS)
    coil = (b["atr_ratio"] < 0.8) & (b["pinch"] < pinch_thr) & sess
    return coil & (b["c"] > b["hi6"]), coil & (b["c"] < b["lo6"])


def fx4_momentum(frames: dict[str, pd.DataFrame]) -> list[dict]:
    """Daily 00:00 UTC rebalance. Score = 7d return % / 7d average ATR14 % of price."""
    names = [s for s in FX if s in frames]
    days = sorted({t for s in names for t in frames[s].index if t.hour == 0})
    trades = []
    for t0 in days:
        scores = {}
        for s in names:
            b = frames[s]
            if t0 not in b.index:
                continue
            i0 = b.index.get_loc(t0)
            if i0 < MOMENTUM_BARS or not np.isfinite(b["atr14"].iat[i0 - 1]):
                continue
            prev_close = b["c"].iat[i0 - 1]
            past = b["c"].iat[i0 - 1 - MOMENTUM_BARS]
            ret = (prev_close / past - 1) * 100
            atr_pct = (b["atr14"].iloc[i0 - MOMENTUM_BARS:i0] / b["c"].iloc[i0 - MOMENTUM_BARS:i0]).mean() * 100
            if atr_pct > 0:
                scores[s] = ret / atr_pct
        if len(scores) < 4:
            continue
        ranked = sorted(scores, key=scores.get, reverse=True)
        legs = [(s, 1) for s in ranked[:2]] + [(s, -1) for s in ranked[-2:]]
        for s, d in legs:
            b = frames[s]
            i0 = b.index.get_loc(t0)
            entry = b["o"].iat[i0]
            t_exit_target = t0 + pd.Timedelta(hours=4 * MOMENTUM_HOLD_BARS)
            exit_candidates = b.index[b.index >= t_exit_target]
            if len(exit_candidates) == 0:
                continue
            j = b.index.get_loc(exit_candidates[0])
            exit_px = b["o"].iat[j]
            a = b["atr14"].iat[i0 - 1]
            gross = d * (exit_px - entry) / entry
            net = gross - FRICTION[s]
            R = net / (SL_MULT * a / entry) if np.isfinite(a) and a > 0 else np.nan
            trades.append({"instrument": s, "strategy": "FX-4", "dir": d, "t_entry": t0,
                           "t_exit": b.index[j], "reason": "time", "net": net, "R": R,
                           "t_signal": t0, "rank_score": scores[s]})
    return trades


# ------------------------------------------------------------ metrics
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
        return {"trades": 0, "win": np.nan, "wlb": np.nan, "pf": np.nan, "exp": np.nan, "dd": np.nan}
    tr = tr.sort_values("t_entry")
    net = tr["net"].to_numpy()
    wins = int((net > 0).sum())
    gl = abs(net[net < 0].sum())
    pf = net[net > 0].sum() / gl if gl > 0 else float("inf")
    eq = np.cumprod(1 + 0.01 * tr["R"].fillna(0).to_numpy())
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = float(((peak - eq) / peak).max() * 100)
    return {"trades": len(tr), "win": wins / len(tr), "wlb": wilson_lower(wins, len(tr)),
            "pf": pf, "exp": float(tr["R"].mean()), "dd": dd}


def period_split(tr: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    if tr.empty:
        return tr, tr
    is_tr = tr[tr["t_exit"] < SPLIT]
    oos_tr = tr[tr["t_entry"] >= SPLIT]
    return is_tr, oos_tr


def gate(s: dict) -> str:
    ok = (s["trades"] >= GO["trades"] and s["pf"] >= GO["pf"]
          and s["wlb"] > GO["wilson_lb"] and s["dd"] <= GO["max_dd"])
    return "GO" if ok else "NO-GO"


# ------------------------------------------------------------ main
def build_frames(conn) -> dict[str, pd.DataFrame]:
    frames = {}
    for sym in INSTRUMENTS:
        h1 = load_1h(conn, sym)
        if h1.empty:
            continue
        frames[sym] = indicators(to_4h(h1))
    return frames


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true")
    args = ap.parse_args()
    conn = connect()
    if args.refresh or conn.execute("SELECT COUNT(*) FROM bars_1h").fetchone()[0] == 0:
        print("Downloading 1H bars via yfinance (730d)...")
        download_1h(conn)
    frames = build_frames(conn)
    print("\n4H bars after weekend hygiene:")
    for s, b in frames.items():
        print(f"  {s:9s} {len(b):5d} bars  {b.index.min():%Y-%m-%d} -> {b.index.max():%Y-%m-%d}")

    all_trades = []
    for s, b in frames.items():
        fr = FRICTION[s]
        bull, bear = fx2_mask(b)
        all_trades += run_barrier(b, bull, 1, fr, s, "FX-2")
        all_trades += run_barrier(b, bear, -1, fr, s, "FX-2")
        cl, cs = fx3_mask(b, COIL_PINCH[s])
        all_trades += run_barrier(b, cl, 1, fr, s, "FX-3")
        all_trades += run_barrier(b, cs, -1, fr, s, "FX-3")
    fx_frames = {k: v for k, v in frames.items() if k in FX}
    all_trades += fx4_momentum(fx_frames)

    trades = pd.DataFrame(all_trades)
    OUT.mkdir(parents=True, exist_ok=True)
    trades.to_csv(OUT / "forex_phase6_oos.csv", index=False)

    rows = []
    strategies = [("FX-2 Liquidity sweep reclaim (08-20 UTC)", "FX-2"),
                  ("FX-3 Volatility coil breakout (08-20 UTC)", "FX-3"),
                  ("FX-4 G7 cross-sectional momentum (24h)", "FX-4")]
    for label, key in strategies:
        sub = trades[trades["strategy"] == key] if len(trades) else trades
        is_tr, oos_tr = period_split(sub)
        ins, oos = summarize(is_tr), summarize(oos_tr)
        rows.append({"Strategy": label, "IS Trades": ins["trades"], "IS Win Rate": ins["win"],
                     "IS Wilson LB": ins["wlb"], "IS Net PF": ins["pf"],
                     "IS Expectancy (R)": ins["exp"], "IS Max DD %": ins["dd"],
                     "OOS Trades": oos["trades"], "OOS Win Rate": oos["win"],
                     "OOS Wilson LB": oos["wlb"], "OOS Net PF": oos["pf"],
                     "OOS Expectancy (R)": oos["exp"], "OOS Max DD %": oos["dd"],
                     "GO": gate(oos)})
    rows.append({"Strategy": "FX-1 COT crowded positioning + sweep (NOT RUN: cftc.gov 403)",
                 "GO": "BLOCKED"})
    res = pd.DataFrame(rows)
    res.to_csv(OUT / "forex_phase6_summary.csv", index=False)

    pd.set_option("display.width", 260)
    print(f"\nSplit: {SPLIT:%Y-%m-%d} UTC. GO gate (OOS): >= {GO['trades']} trades, "
          f"PF >= {GO['pf']}, Wilson LB > {GO['wilson_lb'] * 100:.0f}%, Max DD <= {GO['max_dd']}%")
    for period in ("IS", "OOS"):
        cols = ["Strategy", f"{period} Trades", f"{period} Win Rate", f"{period} Wilson LB",
                f"{period} Net PF", f"{period} Expectancy (R)", f"{period} Max DD %"]
        print(f"\n=== {period} ===")
        print(res[[c for c in cols if c in res.columns]].round(3).to_string(index=False))
    print("\n=== OOS vs GO gate ===")
    print(res[["Strategy", "OOS Trades", "OOS Net PF", "OOS Wilson LB", "OOS Max DD %", "GO"]]
          .round(3).to_string(index=False))
    print(f"\nTrade log: {OUT / 'forex_phase6_oos.csv'} ({len(trades)} trades)")


if __name__ == "__main__":
    main()
