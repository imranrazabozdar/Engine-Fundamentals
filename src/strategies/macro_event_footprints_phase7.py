"""Phase 7: pre-event footprints ahead of scheduled US macro releases.

Events
  FOMC decisions : 14:00 America/New_York (18:00 UTC EDT / 19:00 UTC EST). Dates are taken
                   from federalreserve.gov/monetarypolicy/fomccalendars.htm (decision day =
                   second day of each meeting). Only dates inside Aug 2024 - Nov 2026 are used.
  CPI, NFP       : 08:30 America/New_York (12:30 / 13:30 UTC). BLS is not reachable from this
                   sandbox, so these are read from data/macro/cpi_nfp_calendar.csv
                   (columns: event,release_date,release_time_et). If the file is missing,
                   the run covers FOMC only and says so.

Release time R is mapped to the 4H bar E that contains it (E = floor(R, 4h)).
Signal bars are the two closed bars before E (E-8h and E-4h). Entry = open of bar E.

Strategies (all: SL 2.0x ATR14, TP 4.0x ATR14, max hold 48h = 12 bars,
friction 0.07% fee + 0.13% news slippage = 0.20%, actual funding paid/received):
  Macro-1  quiet 8h absorption: |close(E-4h) - open(E-8h)| < 0.75 ATR14 and 2-bar volume
           > 1.4 x (2 x SMA20 volume). Direction = sign of the 8h net change.
  Macro-2  funding skew: trailing 8h funding percentile (30-day) >= 85% with close > EMA20
           -> long; <= 15% with close < EMA20 -> short.
  Macro-3  sniper wallets, zero lookahead:
             Selection (data before 2026-03-24 only): 4H shock candles with |close-open| >
             3.5 ATR14 across the 10 coins. A wallet qualifies with >= 6 opening fills
             1h-12h before shock candles and >= 65% of them in the shock direction.
             OOS trigger: a qualifying wallet opens a fill 0-12h before a release -> trade
             in the fill direction, entry at the next 4H open after the fill.

Train/test split at 2026-03-24 (entries before the split = IS, entries on/after = OOS).

Run from the repo root:
    python3 src/strategies/macro_event_footprints_phase7.py
"""
from __future__ import annotations

import math
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from precursor_reverse_engineer import DB, OUT, load, universe  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
MACRO_CSV = ROOT / "data" / "macro" / "cpi_nfp_calendar.csv"

H1, H4 = 3_600_000, 14_400_000
SPLIT_MS = int(pd.Timestamp("2026-03-24", tz="UTC").timestamp() * 1000)
WINDOW_START = pd.Timestamp("2024-08-01", tz="UTC")
WINDOW_END = pd.Timestamp("2026-11-30", tz="UTC")
EXCLUDE = {"ZEC"}
SL, TP, HOLD = 2.0, 4.0, 12
FRICTION = 0.0020
QUIET_ATR, VOL_MULT = 0.75, 1.4
FUND_HI, FUND_LO = 0.85, 0.15
SHOCK_ATR = 3.5
SNIPER_MIN_ENTRIES, SNIPER_MIN_ACC = 6, 0.65
GO = {"trades": 50, "pf": 1.30, "wilson_lb": 0.40, "max_dd": 20.0}

# FOMC decision days (second day of each meeting), from federalreserve.gov
FOMC_DECISIONS = [
    "2024-09-18", "2024-11-07", "2024-12-18",
    "2025-01-29", "2025-03-19", "2025-05-07", "2025-06-18", "2025-07-30",
    "2025-09-17", "2025-10-29", "2025-12-10",
    "2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29",
    "2026-09-16", "2026-10-28",
]


# ------------------------------------------------------------ calendar
def et_to_utc(date_str: str, time_str: str) -> pd.Timestamp:
    local = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M").replace(
        tzinfo=ZoneInfo("America/New_York"))
    return pd.Timestamp(local.astimezone(timezone.utc))


def build_calendar() -> tuple[pd.DataFrame, bool]:
    rows = [{"event": "FOMC", "release_utc": et_to_utc(d, "14:00")} for d in FOMC_DECISIONS]
    csv_present = MACRO_CSV.exists()
    if csv_present:
        df = pd.read_csv(MACRO_CSV)
        for r in df.itertuples(index=False):
            rows.append({"event": str(r.event).upper(),
                         "release_utc": et_to_utc(str(r.release_date), str(r.release_time_et))})
    cal = pd.DataFrame(rows)
    cal = cal[(cal["release_utc"] >= WINDOW_START) & (cal["release_utc"] < WINDOW_END)]
    return cal.sort_values("release_utc").reset_index(drop=True), csv_present


# ------------------------------------------------------------ engine
def funding_between(times, cum, t0, t1) -> float:
    lo = np.searchsorted(times, t0, side="left")
    hi = np.searchsorted(times, t1, side="right")
    return float(cum[hi] - cum[lo])


def simulate(c: pd.DataFrame, fund, e: int, d: int) -> dict | None:
    """Entry at open of bar e, ATR from closed bar e-1, SL 2x / TP 4x, 12 bars."""
    if e < 1 or e >= len(c):
        return None
    a = c["atr14"].iat[e - 1]
    if not np.isfinite(a) or a <= 0:
        return None
    o, h, l, cl = c["o"].to_numpy(), c["h"].to_numpy(), c["l"].to_numpy(), c["c"].to_numpy()
    t = c["t"].to_numpy(dtype=np.int64)
    entry = o[e]
    stop, target = entry - d * SL * a, entry + d * TP * a
    last = min(e + HOLD - 1, len(c) - 1)
    exit_px, exit_j, reason = cl[last], last, "timeout"
    for j in range(e, last + 1):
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
    times, cum = fund
    t_in, t_out = int(t[e]), int(t[exit_j]) + H4
    gross = d * (exit_px - entry) / entry
    net = gross - FRICTION - d * funding_between(times, cum, t_in, t_out - 1)
    R = net / (SL * a / entry)
    return {"t_entry": c.index[e], "t_exit": c.index[exit_j], "dir": d, "reason": reason,
            "net": net, "R": R}


def run(frames, funds, signals: list[tuple]) -> pd.DataFrame:
    """signals: (coin, bar_index, dir, label, event_utc). Sequential per coin."""
    out = []
    busy = {}
    for coin, e, d, label, ev in sorted(signals, key=lambda s: (s[0], s[1])):
        c = frames[coin]
        if e >= len(c):
            continue
        if coin in busy and e <= busy[coin]:
            continue
        s = simulate(c, funds[coin], e, d)
        if s is None:
            continue
        busy[coin] = c.index.get_loc(s["t_exit"])
        out.append({**s, "coin": coin, "strategy": label, "event_utc": ev})
    return pd.DataFrame(out)


# ------------------------------------------------------------ metrics
def wilson_lower(wins, n, z=1.96):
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
    eq = np.cumprod(1 + 0.01 * tr["R"].to_numpy())
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = float(((peak - eq) / peak).max() * 100)
    return {"trades": len(tr), "win": wins / len(tr), "wlb": wilson_lower(wins, len(tr)),
            "pf": pf, "exp": float(tr["R"].mean()), "dd": dd}


def split(tr: pd.DataFrame):
    if tr.empty:
        return tr, tr
    return tr[tr["t_exit"] < pd.Timestamp(SPLIT_MS, unit="ms", tz="UTC")], \
        tr[tr["t_entry"] >= pd.Timestamp(SPLIT_MS, unit="ms", tz="UTC")]


def gate(s):
    ok = (s["trades"] >= GO["trades"] and s["pf"] >= GO["pf"]
          and s["wlb"] > GO["wilson_lb"] and s["dd"] <= GO["max_dd"])
    return "GO" if ok else "NO-GO"


# ------------------------------------------------------------ signals
def macro_signals(frames, cal: pd.DataFrame):
    m1, m2 = [], []
    for ev in cal.itertuples(index=False):
        R = ev.release_utc
        E_open = pd.Timestamp((int(R.value) // (H4 * 10**6)) * H4 * 10**6, tz="UTC")
        for coin, c in frames.items():
            if E_open not in c.index:
                continue
            e = c.index.get_loc(E_open)
            if e < 21:
                continue
            p, q = e - 2, e - 1
            net = c["c"].iat[q] - c["o"].iat[p]
            a = c["atr14"].iat[q]
            vol2 = c["v"].iat[p] + c["v"].iat[q]
            sma20 = c["v"].rolling(20).mean().iat[q]
            if np.isfinite(a) and a > 0 and net != 0 and abs(net) < QUIET_ATR * a \
                    and np.isfinite(sma20) and vol2 > VOL_MULT * 2 * sma20:
                m1.append((coin, e, int(np.sign(net)), "Macro-1", R))
            f = c["fund8_pct"].iat[q]
            ema = c["ema20"].iat[q]
            cl = c["c"].iat[q]
            if np.isfinite(f) and np.isfinite(ema):
                if f >= FUND_HI and cl > ema:
                    m2.append((coin, e, 1, "Macro-2", R))
                elif f <= FUND_LO and cl < ema:
                    m2.append((coin, e, -1, "Macro-2", R))
    return m1, m2


def shock_candles(frames, cutoff_ms: int):
    """All pre-cutoff 4H shock candles: (coin, open_time_utc, dir)."""
    out = []
    for coin, c in frames.items():
        t = c["t"].to_numpy(dtype=np.int64)
        body = (c["c"] - c["o"]).to_numpy()
        atr_prev = c["atr14"].shift(1).to_numpy()
        ok = np.isfinite(atr_prev) & (atr_prev > 0) & (t + H4 <= cutoff_ms)
        hit = ok & (np.abs(body) > SHOCK_ATR * np.where(ok, atr_prev, np.inf))
        for i in np.where(hit)[0]:
            out.append((coin, c.index[i], int(np.sign(body[i]))))
    return out


def sniper_wallets(conn, frames, cutoff_ms: int) -> pd.DataFrame:
    pool = [r[0] for r in conn.execute("SELECT address FROM wallets WHERE is_hft = 0")]
    coins = list(frames)
    shocks = shock_candles(frames, cutoff_ms)
    fills = pd.read_sql_query(
        "SELECT user, coin, dir, time FROM fills WHERE time < ? AND dir LIKE 'Open%' "
        f"AND user IN ({','.join('?' * len(pool))}) AND coin IN ({','.join('?' * len(coins))})",
        conn, params=[cutoff_ms, *pool, *coins])
    fills["fdir"] = np.where(fills["dir"].str.contains("Long"), 1, -1)
    fills["t"] = pd.to_datetime(fills["time"], unit="ms", utc=True)
    rows = []
    for coin, st, sd in shocks:
        window = fills[(fills["coin"] == coin) & (fills["t"] >= st - pd.Timedelta(hours=12))
                       & (fills["t"] <= st - pd.Timedelta(hours=1))]
        for r in window.itertuples(index=False):
            rows.append({"user": r.user, "hit": int(r.fdir == sd)})
    if not rows:
        return pd.DataFrame(columns=["user", "entries", "accuracy"])
    agg = pd.DataFrame(rows).groupby("user")["hit"].agg(entries="count", hits="sum").reset_index()
    agg["accuracy"] = agg["hits"] / agg["entries"]
    return agg[(agg["entries"] >= SNIPER_MIN_ENTRIES) & (agg["accuracy"] >= SNIPER_MIN_ACC)]


def macro3_signals(conn, frames, funds, cal, sniper: pd.DataFrame):
    if sniper.empty:
        return []
    wallets = sniper["user"].tolist()
    coins = list(frames)
    fills = pd.read_sql_query(
        "SELECT user, coin, dir, time FROM fills WHERE dir LIKE 'Open%' "
        f"AND user IN ({','.join('?' * len(wallets))}) AND coin IN ({','.join('?' * len(coins))})",
        conn, params=[*wallets, *coins])
    fills["fdir"] = np.where(fills["dir"].str.contains("Long"), 1, -1)
    fills["t"] = pd.to_datetime(fills["time"], unit="ms", utc=True)
    fills = fills[fills["t"] >= pd.Timestamp(SPLIT_MS, unit="ms", tz="UTC")]
    out = []
    for ev in cal.itertuples(index=False):
        R = ev.release_utc
        w = fills[(fills["t"] >= R - pd.Timedelta(hours=12)) & (fills["t"] < R)]
        for r in w.itertuples(index=False):
            c = frames[r.coin]
            k = c.index.searchsorted(r.t, side="right") - 1
            if k < 0 or k + 1 >= len(c):
                continue
            out.append((r.coin, k + 1, int(r.fdir), "Macro-3", R))
    return out


# ------------------------------------------------------------ main
def main():
    cutoff = pd.Timestamp(SPLIT_MS, unit="ms", tz="UTC")
    coins = [c for c in universe() if c not in EXCLUDE]
    conn = sqlite3.connect(DB)
    frames, funds = {}, {}
    for c in coins:
        df = load(conn, c)
        df.index = pd.to_datetime(df["t"], unit="ms", utc=True)
        frames[c] = df
        f = pd.read_sql_query("SELECT time, rate FROM funding WHERE coin=? ORDER BY time",
                              conn, params=(c,))
        funds[c] = (f["time"].to_numpy(dtype=np.int64),
                    np.concatenate([[0.0], np.cumsum(f["rate"].to_numpy(dtype=float))]))

    cal, csv_present = build_calendar()
    print(f"Coins ({len(coins)}): {coins}")
    print(f"Split: {cutoff:%Y-%m-%d} UTC")
    print(f"Calendar: {len(cal)} events ({cal['event'].value_counts().to_dict()})")
    if not csv_present:
        print(f"  NOTE: {MACRO_CSV} not found. CPI and NFP are NOT included. "
              "Only FOMC decisions are tested.")

    m1, m2 = macro_signals(frames, cal)
    sniper = sniper_wallets(conn, frames, SPLIT_MS)
    m3 = macro3_signals(conn, frames, funds, cal, sniper)
    conn.close()
    print(f"Sniper wallets selected pre-cutoff: {len(sniper)}")

    results = {
        "Macro-1 Quiet volume absorption": run(frames, funds, m1),
        "Macro-2 Funding skew": run(frames, funds, m2),
        "Macro-3 Sniper wallets (zero lookahead)": run(frames, funds, m3),
    }
    rows, all_tr = [], []
    for name, tr in results.items():
        if not tr.empty:
            all_tr.append(tr.assign(strategy=name))
        is_tr, oos_tr = split(tr)
        ins, oos = summarize(is_tr), summarize(oos_tr)
        rows.append({"Strategy": name,
                     "IS Trades": ins["trades"], "IS Win Rate": ins["win"],
                     "IS Wilson LB": ins["wlb"], "IS Net PF": ins["pf"],
                     "IS Expectancy (R)": ins["exp"], "IS Max DD %": ins["dd"],
                     "OOS Trades": oos["trades"], "OOS Win Rate": oos["win"],
                     "OOS Wilson LB": oos["wlb"], "OOS Net PF": oos["pf"],
                     "OOS Expectancy (R)": oos["exp"], "OOS Max DD %": oos["dd"],
                     "GO": gate(oos)})
    res = pd.DataFrame(rows)
    OUT.mkdir(parents=True, exist_ok=True)
    res.to_csv(OUT / "phase7_macro_footprints.csv", index=False)
    if all_tr:
        pd.concat(all_tr, ignore_index=True).to_csv(OUT / "phase7_macro_trades.csv", index=False)

    pd.set_option("display.width", 260)
    print(f"\nGO gate (OOS macro trades): >= {GO['trades']}, PF >= {GO['pf']}, "
          f"Wilson LB > {GO['wilson_lb'] * 100:.0f}%, Max DD <= {GO['max_dd']}%")
    print("Caveat: Macro-3 IS uses wallets selected on the same pre-cutoff data, so its IS "
          "result is in-sample by construction.")
    for period in ("IS", "OOS"):
        cols = ["Strategy", f"{period} Trades", f"{period} Win Rate", f"{period} Wilson LB",
                f"{period} Net PF", f"{period} Expectancy (R)", f"{period} Max DD %"]
        print(f"\n=== {period} ===")
        print(res[cols].round(3).to_string(index=False))
    print("\n=== OOS vs GO gate ===")
    print(res[["Strategy", "OOS Trades", "OOS Net PF", "OOS Wilson LB", "OOS Max DD %", "GO"]]
          .round(3).to_string(index=False))


if __name__ == "__main__":
    main()
