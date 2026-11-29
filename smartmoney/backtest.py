"""Step 2: 70/30 out-of-sample copy-trading ablation on BTC/ETH/SOL 4H.

Strategies (all share the same triple-barrier exits and costs):
  1 Baseline  : any selected wallet opens a BTC/ETH/SOL trade
  2 Layer A   : >= 2 independent wallet clusters enter the same direction within 12h
  3 Layer B   : Layer A + EMA20/EMA50 trend + RSI limits + funding not crowded against us
  4 Layer C   : Layer A candidates scored by a purged LightGBM meta-labeler, trade if P >= 0.60

Assumptions (not fixed by the spec, stated in the output):
  - Entry: open of the first 4H candle that starts after the signal time.
  - Barriers: SL = 1.5 x ATR(14), TP = 3.0 x ATR(14), both from the last closed candle.
    Max hold = 18 candles (72h). If SL and TP both fall inside one candle, SL is assumed first.
  - Costs: 0.07% round trip taker fee + 0.05% slippage, plus funding paid/received each hour.
  - Wallet clustering uses only the training period (correlation >= 0.15 of hourly signed
    entries, with co-entries within 15 minutes required).
  - Crowding threshold: average funding over the prior 8h above +0.01%/h (longs) or below
    -0.01%/h (shorts) blocks the trade.
  - Expectancy is in R, where 1R = the stop distance.
  - Max drawdown uses 1% risk per trade, compounded in entry order.
"""
from __future__ import annotations

import math
import sqlite3

import numpy as np
import pandas as pd

from . import config

H4 = 4 * 3_600_000
H1 = 3_600_000
COST = 0.0012            # 0.07% fee + 0.05% slippage, round trip, as a fraction of notional
MAX_HOLD = 18            # 4H candles = 72h
SL_MULT, TP_MULT = 1.5, 3.0
CROWD_THRESH = 0.0001    # 0.01% per hour
META_THRESH = 0.60
CLUSTER_CORR = 0.15
CLUSTER_WINDOW_MS = 15 * 60_000
CONSENSUS_WINDOW_MS = 12 * H1 * 1
COINS = ["BTC", "ETH", "SOL"]
WARMUP = 101  # candles needed for ATR percentile and prior-bar features


# ----------------------------------------------------------------- data
def load_candles(conn: sqlite3.Connection, coin: str) -> pd.DataFrame:
    df = pd.read_sql_query(
        "SELECT t,o,h,l,c,v FROM candles WHERE coin=? AND interval='4h' ORDER BY t", conn,
        params=(coin,))
    prev_c = df["c"].shift(1)
    tr = pd.concat([df["h"] - df["l"], (df["h"] - prev_c).abs(), (df["l"] - prev_c).abs()], axis=1).max(axis=1)
    df["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    df["ema20"] = df["c"].ewm(span=20, adjust=False).mean()
    df["ema50"] = df["c"].ewm(span=50, adjust=False).mean()
    delta = df["c"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    df["rsi"] = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    df["vol_ratio"] = df["v"] / df["v"].rolling(20).mean()
    df["atr_pct"] = df["atr"].rolling(100).rank(pct=True)
    return df.reset_index(drop=True)


def load_funding(conn: sqlite3.Connection, coin: str) -> tuple[np.ndarray, np.ndarray]:
    df = pd.read_sql_query(
        "SELECT time, rate FROM funding WHERE coin=? ORDER BY time", conn, params=(coin,))
    return df["time"].to_numpy(dtype=np.int64), df["rate"].to_numpy(dtype=float)


def funding_sum(f, t0: int, t1: int) -> float:
    times, rates = f
    lo, hi = np.searchsorted(times, t0, "left"), np.searchsorted(times, t1, "right")
    return float(rates[lo:hi].sum())


def funding_mean(f, t0: int, t1: int) -> float:
    times, rates = f
    lo, hi = np.searchsorted(times, t0, "left"), np.searchsorted(times, t1, "left")
    return float(rates[lo:hi].mean()) if hi > lo else 0.0


# ---------------------------------------------------------- simulation
def simulate(candles: pd.DataFrame, fund, i: int, d: int, sl_mult: float = SL_MULT,
             tp_mult: float = TP_MULT, max_hold: int = MAX_HOLD) -> dict | None:
    """Triple-barrier exit from entry candle i in direction d (+1 long, -1 short)."""
    if i < 1 or i >= len(candles):
        return None
    atr = candles.at[i - 1, "atr"]
    if not np.isfinite(atr) or atr <= 0:
        return None
    entry = candles.at[i, "o"]
    t_entry = int(candles.at[i, "t"])
    sl = entry - d * sl_mult * atr
    tp = entry + d * tp_mult * atr
    last = min(i + max_hold - 1, len(candles) - 1)
    exit_px, exit_j, reason = None, last, "timeout"
    for j in range(i, last + 1):
        hi, lo, o = candles.at[j, "h"], candles.at[j, "l"], candles.at[j, "o"]
        if d == 1:
            hit_sl, hit_tp = lo <= sl, hi >= tp
        else:
            hit_sl, hit_tp = hi >= sl, lo <= tp
        if hit_sl:  # SL first when both hit in one candle (conservative)
            exit_px = o if ((d == 1 and o <= sl) or (d == -1 and o >= sl)) else sl
            exit_j, reason = j, "SL"
            break
        if hit_tp:
            exit_px = o if ((d == 1 and o >= tp) or (d == -1 and o <= tp)) else tp
            exit_j, reason = j, "TP"
            break
    if exit_px is None:
        exit_px = candles.at[last, "c"]
    t_exit = int(candles.at[exit_j, "t"])
    gross = d * (exit_px - entry) / entry
    fund_cost = -d * funding_sum(fund, t_entry, t_exit)
    net = gross - COST + fund_cost
    risk = sl_mult * atr / entry
    return {"entry_idx": i, "exit_idx": exit_j, "t_entry": t_entry, "t_exit": t_exit,
            "dir": d, "reason": reason, "net": net, "R": net / risk,
            "label": 1 if reason == "TP" else 0}


def entry_index(candles: pd.DataFrame, t_signal: int) -> int:
    target = (t_signal // H4 + 1) * H4
    return int(np.searchsorted(candles["t"].to_numpy(), target, "left"))


# ---------------------------------------------------------- signals
def build_events(trades: pd.DataFrame, candles_by: dict, funds: dict) -> pd.DataFrame:
    """One row per (wallet entry) on BTC/ETH/SOL, mapped to its 4H entry candle."""
    rows = []
    t = trades[trades["coin"].isin(COINS)]
    for r in t.itertuples(index=False):
        c = candles_by[r.coin]
        i = entry_index(c, int(r.open_t))
        if i >= len(c):
            continue
        rows.append({"coin": r.coin, "dir": int(r.dir), "t_signal": int(r.open_t),
                     "i": i, "t_entry": int(c.at[i, "t"]), "wallet": r.user})
    ev = pd.DataFrame(rows)
    return ev.drop_duplicates(["coin", "dir", "i", "wallet"]).sort_values("t_entry").reset_index(drop=True)


def wallet_clusters(ev: pd.DataFrame, candles_by: dict, split_t: int) -> dict[str, int]:
    """Union wallets whose co-entries (within 15min) have hourly correlation >= 0.15."""
    tr = ev[ev["t_entry"] < split_t]
    if tr.empty:
        return {w: k for k, w in enumerate(ev["wallet"].unique())}
    t0 = int(tr["t_entry"].min())
    hours = int((split_t - t0) // H1) + 1
    wallets = sorted(tr["wallet"].unique())
    idx = {w: k for k, w in enumerate(wallets)}
    mat = np.zeros((len(wallets), hours * len(COINS)))
    for r in tr.itertuples(index=False):
        h = int((r.t_entry - t0) // H1)
        mat[idx[r.wallet], COINS.index(r.coin) * hours + h] += r.dir
    parent = list(range(len(wallets)))

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    tr_sorted = tr.sort_values("t_entry")
    times = tr_sorted["t_entry"].to_numpy()
    wl = tr_sorted["wallet"].to_numpy()
    seen = set()
    for k in range(len(tr_sorted)):
        lo = np.searchsorted(times, times[k] - CLUSTER_WINDOW_MS, "left")
        for m in range(lo, k):
            a, b = wl[k], wl[m]
            if a == b or (a, b) in seen:
                continue
            seen.add((a, b))
            if np.std(mat[idx[a]]) == 0 or np.std(mat[idx[b]]) == 0:
                continue
            corr = np.corrcoef(mat[idx[a]], mat[idx[b]])[0, 1]
            if corr >= CLUSTER_CORR:
                parent[find(idx[a])] = find(idx[b])
    roots = {}
    out = {}
    for w in wallets:
        r = find(idx[w])
        out[w] = roots.setdefault(r, len(roots))
    for w in ev["wallet"].unique():
        out.setdefault(w, len(roots) + len(out))
    return out


def layer_a(ev: pd.DataFrame, clusters: dict[str, int]) -> pd.DataFrame:
    """Consensus: >= 2 distinct clusters enter the same coin+direction within 12h."""
    ev = ev.assign(cluster=ev["wallet"].map(clusters))
    out = []
    for (coin, d), g in ev.groupby(["coin", "dir"]):
        g = g.sort_values("t_entry")
        times, cl = g["t_entry"].to_numpy(), g["cluster"].to_numpy()
        for k in range(len(g)):
            lo = np.searchsorted(times, times[k] - CONSENSUS_WINDOW_MS, "left")
            n = len(set(cl[lo:k + 1]))
            if n >= 2:
                out.append({"coin": coin, "dir": d, "i": int(g.iloc[k]["i"]),
                            "t_entry": int(times[k]), "clusters": n, "wallet": g.iloc[k]["wallet"]})
    res = pd.DataFrame(out)
    if res.empty:
        return res
    return res.drop_duplicates(["coin", "dir", "i"]).sort_values("t_entry").reset_index(drop=True)


def add_features(sig: pd.DataFrame, candles_by: dict, funds: dict) -> pd.DataFrame:
    btc = candles_by["BTC"]
    feats = []
    for r in sig.itertuples(index=False):
        c, f = candles_by[r.coin], funds[r.coin]
        i, d, t = r.i, r.dir, r.t_entry
        f8 = funding_mean(f, t - 8 * H1, t)
        f8_prev = funding_mean(f, t - 16 * H1, t - 8 * H1)
        bi = np.searchsorted(btc["t"].to_numpy(), c.at[i - 1, "t"], "left")
        btc_ret = btc.at[bi, "c"] / btc.at[max(bi - 6, 0), "c"] - 1 if bi >= 6 else np.nan
        feats.append({"f8": f8, "fund_vel": f8 - f8_prev,
                      "atr_pct": c.at[i - 1, "atr_pct"], "vol_ratio": c.at[i - 1, "vol_ratio"],
                      "btc_ret24": btc_ret, "trend": 1 if c.at[i - 1, "ema20"] > c.at[i - 1, "ema50"] else -1,
                      "rsi": c.at[i - 1, "rsi"], "coin_code": COINS.index(r.coin)})
    return pd.concat([sig.reset_index(drop=True), pd.DataFrame(feats)], axis=1)


def layer_b_mask(sig: pd.DataFrame) -> pd.Series:
    long_ok = (sig["dir"] == 1) & (sig["trend"] == 1) & (sig["rsi"] < 68) & (sig["f8"] <= CROWD_THRESH)
    short_ok = (sig["dir"] == -1) & (sig["trend"] == -1) & (sig["rsi"] > 32) & (sig["f8"] >= -CROWD_THRESH)
    return long_ok | short_ok


# ---------------------------------------------------------- metrics
def wilson_lower(wins: int, n: int, z: float = 1.96) -> float:
    if n == 0:
        return float("nan")
    p = wins / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (centre - margin) / denom


def summarize(trades: list[dict]) -> dict:
    if not trades:
        return {"OOS trades": 0, "Win rate": np.nan, "Wilson 95% LB": np.nan,
                "Net PF": np.nan, "Expectancy (R)": np.nan, "Max DD %": np.nan}
    df = pd.DataFrame(trades).sort_values("t_entry")
    net = df["net"].to_numpy()
    wins = int((net > 0).sum())
    gp, gl = net[net > 0].sum(), abs(net[net < 0].sum())
    pf = gp / gl if gl > 0 else float("inf")
    eq = np.cumprod(1 + 0.01 * df["R"].to_numpy())
    peak = np.maximum.accumulate(np.concatenate([[1.0], eq]))[1:]
    dd = float(((peak - eq) / peak).max() * 100)
    return {"OOS trades": len(df), "Win rate": wins / len(df),
            "Wilson 95% LB": wilson_lower(wins, len(df)), "Net PF": pf,
            "Expectancy (R)": float(df["R"].mean()), "Max DD %": dd}


# ---------------------------------------------------------- meta-labeler
FEATURES = ["dir", "f8", "fund_vel", "atr_pct", "vol_ratio", "btc_ret24", "clusters", "coin_code"]


def train_meta(train: pd.DataFrame):
    import lightgbm as lgb
    model = lgb.LGBMClassifier(n_estimators=200, learning_rate=0.05, num_leaves=15,
                               min_child_samples=10, subsample=0.8, colsample_bytree=0.8,
                               random_state=7, verbose=-1)
    model.fit(train[FEATURES].astype(float), train["label"])
    return model


def run_phase2(conn: sqlite3.Connection, trades: pd.DataFrame, split_frac: float = 0.70):
    candles_by = {c: load_candles(conn, c) for c in COINS}
    funds = {c: load_funding(conn, c) for c in COINS}
    first_t = max(int(candles_by[c]["t"].min()) for c in COINS)
    last_t = int(candles_by["BTC"]["t"].max())
    split_t = first_t + int((last_t - first_t) * split_frac)

    ev = build_events(trades, candles_by, funds)
    ev = ev[(ev["t_entry"] >= first_t) & (ev["i"] >= WARMUP)].reset_index(drop=True)
    clusters = wallet_clusters(ev, candles_by, split_t)
    a = layer_a(ev, clusters)
    if not a.empty:
        a = a[a["i"] >= WARMUP].reset_index(drop=True)

    # Simulate outcomes for every candidate entry.
    def sim_rows(df):
        out = []
        for r in df.itertuples(index=False):
            s = simulate(candles_by[r.coin], funds[r.coin], int(r.i), int(r.dir))
            if s:
                out.append({**r._asdict(), **s, "coin": r.coin})
        return pd.DataFrame(out)

    base = sim_rows(ev.drop_duplicates(["coin", "dir", "i"]))
    lay_a = sim_rows(a) if not a.empty else pd.DataFrame()
    if not a.empty:
        a_feat = add_features(a, candles_by, funds)
        lay_a_feat = sim_rows(a_feat)
        lay_a = lay_a_feat
        lay_b = lay_a_feat[layer_b_mask(lay_a_feat)]
    else:
        lay_a_feat = pd.DataFrame()
        lay_b = pd.DataFrame()

    # Layer C: purged walk-forward meta-labeler on the Layer A candidate set.
    meta_note = ""
    lay_c = pd.DataFrame()
    if not lay_a_feat.empty:
        # purge: a training label's horizon must end before the test period starts
        train = lay_a_feat[lay_a_feat["t_exit"] < split_t]
        test = lay_a_feat[lay_a_feat["t_entry"] >= split_t]
        if len(train) >= 30 and train["label"].nunique() == 2 and len(test):
            model = train_meta(train)
            p = model.predict_proba(test[FEATURES].astype(float))[:, 1]
            lay_c = test[p >= META_THRESH].copy()
            meta_note = f"train n={len(train)}, OOS candidates={len(test)}, threshold={META_THRESH}"
        else:
            meta_note = f"SKIPPED: train n={len(train)} (need >=30 and both classes)"

    oos = lambda df: df[df["t_entry"] >= split_t].to_dict("records") if len(df) else []
    results = {
        "1 Baseline (blind copy)": summarize(oos(base)),
        "2 Layer A (consensus)": summarize(oos(lay_a)),
        "3 Layer B (+ technical & crowding)": summarize(oos(lay_b)),
        "4 Layer C (+ meta-labeler)": summarize(oos(lay_c)),
    }
    table = pd.DataFrame(results).T
    info = {"split_utc": pd.to_datetime(split_t, unit="ms"),
            "first_candle_utc": pd.to_datetime(first_t, unit="ms"),
            "clusters": len(set(clusters.values())), "wallets": len(clusters),
            "meta": meta_note}
    return table, info
