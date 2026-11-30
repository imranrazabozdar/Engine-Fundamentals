"""Protocol reserve-sustainability analysis from deposit / withdrawal events.

Input CSV columns (header required):
    timestamp   ISO-8601 or unix seconds (UTC)
    direction   deposit|withdraw  (aliases: in|out, inflow|outflow)
    amount_usd  positive number

Derived daily series (UTC days):
    daily_inflow, daily_outflow, net_flow, cumulative_net,
    outflow_inflow_ratio        = outflow / inflow  (NaN when inflow is 0)
    net_inflow_velocity_7d     = mean daily net flow over the trailing 7 days (USD/day)
    coverage_days              = (start_reserve + cumulative_net) / mean daily outflow over 7d
                                 i.e. how many days of current withdrawal pace the reserve covers.
                                 Only computed when start_reserve is given (NaN otherwise), because
                                 without a known reserve the running net flow is not a reserve.

Alerts (early warning of reserve drain):
    RATIO_ABOVE_1   outflow > inflow on each of N consecutive days (default N=3)
    VELOCITY_NEG    7-day net velocity < 0 on N consecutive days
    COVERAGE_LOW    coverage_days < coverage_threshold (default 7 days; needs start_reserve)
"""
from __future__ import annotations

import numpy as np
import pandas as pd

IN_ALIASES = {"deposit", "in", "inflow"}
OUT_ALIASES = {"withdraw", "withdrawal", "out", "outflow"}


def load_events(path_or_df) -> pd.DataFrame:
    df = pd.read_csv(path_or_df) if not isinstance(path_or_df, pd.DataFrame) else path_or_df.copy()
    missing = {"timestamp", "direction", "amount_usd"} - set(df.columns)
    if missing:
        raise ValueError(f"missing columns: {sorted(missing)}")
    ts = df["timestamp"]
    if pd.api.types.is_numeric_dtype(ts):
        df["ts"] = pd.to_datetime(ts, unit="s", utc=True)
    else:
        df["ts"] = pd.to_datetime(ts, utc=True)
    d = df["direction"].astype(str).str.strip().str.lower()
    kind = pd.Series(np.select([d.isin(IN_ALIASES), d.isin(OUT_ALIASES)],
                               ["in", "out"], default=None), index=df.index)
    if kind.isna().any():
        raise ValueError(f"unknown direction values: {sorted(set(d[kind.isna()]))}")
    df["kind"] = kind
    df["amount_usd"] = df["amount_usd"].astype(float)
    if (df["amount_usd"] < 0).any():
        raise ValueError("amount_usd must be non-negative")
    return df[["ts", "kind", "amount_usd"]].sort_values("ts").reset_index(drop=True)


def daily_flows(events: pd.DataFrame, start_reserve: float | None = None,
                coverage_threshold: float = 7.0) -> pd.DataFrame:
    e = events.copy()
    e["date"] = e["ts"].dt.floor("D")
    g = e.pivot_table(index="date", columns="kind", values="amount_usd",
                      aggfunc="sum", fill_value=0.0)
    for c in ("in", "out"):
        if c not in g:
            g[c] = 0.0
    idx = pd.date_range(g.index.min(), g.index.max(), freq="D", tz="UTC")
    g = g.reindex(idx, fill_value=0.0)
    out = pd.DataFrame(index=idx)
    out["daily_inflow"] = g["in"]
    out["daily_outflow"] = g["out"]
    out["net_flow"] = out["daily_inflow"] - out["daily_outflow"]
    out["cumulative_net"] = out["net_flow"].cumsum()
    out["outflow_inflow_ratio"] = np.where(out["daily_inflow"] > 0,
                                           out["daily_outflow"] / out["daily_inflow"].where(
                                               out["daily_inflow"] > 0), np.nan)
    out["net_inflow_velocity_7d"] = out["net_flow"].rolling(7, min_periods=1).mean()
    out_7d = out["daily_outflow"].rolling(7, min_periods=1).mean()
    if start_reserve is None:
        out["coverage_days"] = np.nan
    else:
        reserves = start_reserve + out["cumulative_net"]
        with np.errstate(divide="ignore", invalid="ignore"):
            out["coverage_days"] = np.where(out_7d > 0, reserves / out_7d, np.inf)
    out.attrs["coverage_threshold"] = coverage_threshold
    return out


def _consecutive(mask: pd.Series, n: int) -> pd.Series:
    run = mask.astype(int).groupby((~mask).cumsum()).cumsum()
    return run >= n


def alerts(daily: pd.DataFrame, consecutive: int = 3,
           coverage_threshold: float | None = None) -> pd.DataFrame:
    thr = coverage_threshold if coverage_threshold is not None else daily.attrs.get(
        "coverage_threshold", 7.0)
    flags = {
        "RATIO_ABOVE_1": _consecutive(daily["outflow_inflow_ratio"].fillna(np.inf) > 1, consecutive),
        "VELOCITY_NEG": _consecutive(daily["net_inflow_velocity_7d"] < 0, consecutive),
        "COVERAGE_LOW": (daily["coverage_days"] < thr).fillna(False),
    }
    rows = []
    for code, mask in flags.items():
        for ts in daily.index[mask.fillna(False).to_numpy()]:
            rows.append({"date": ts.strftime("%Y-%m-%d"), "alert": code})
    return pd.DataFrame(rows, columns=["date", "alert"])


def analyse(path_or_df, start_reserve: float | None = None, consecutive: int = 3,
            coverage_threshold: float = 7.0) -> dict:
    events = load_events(path_or_df)
    daily = daily_flows(events, start_reserve, coverage_threshold)
    al = alerts(daily, consecutive, coverage_threshold)
    last = daily.iloc[-1]
    return {
        "days": int(len(daily)),
        "total_inflow": float(daily["daily_inflow"].sum()),
        "total_outflow": float(daily["daily_outflow"].sum()),
        "latest_cumulative_net": float(last["cumulative_net"]),
        "latest_velocity_7d": float(last["net_inflow_velocity_7d"]),
        "latest_coverage_days": float(last["coverage_days"]),
        "alerts": al.to_dict("records"),
        "daily": daily,
    }


def events_from_logs(decoded: list[dict], price_usd: float, decimals: int = 18,
                     mode: str = "contract", holder: str | None = None) -> pd.DataFrame:
    """Convert decoded explorer logs (contract_auditor.decode_logs) into the flow CSV shape.

    mode="contract": the protocol emits Deposit (inflow) and Withdrawal (outflow) events.
    mode="holder":   Transfer events for a holder address. Transfers into holder are inflows,
                     transfers out are outflows. Requires holder.
    amount_usd = amount_raw / 10**decimals * price_usd. price_usd is a single price, so the
    USD series is only as accurate as that price. Use a historical price feed for long windows.
    """
    if price_usd <= 0:
        raise ValueError("price_usd must be > 0")
    if mode not in {"contract", "holder"}:
        raise ValueError("mode must be 'contract' or 'holder'")
    if mode == "holder" and not holder:
        raise ValueError("holder address is required in holder mode")
    rows = []
    h = holder.lower() if holder else None
    for d in decoded:
        usd = d["amount_raw"] / 10 ** decimals * price_usd
        if usd <= 0:
            continue
        ts = d["timestamp"]
        if mode == "contract":
            if d["kind"] == "Deposit":
                rows.append((ts, "deposit", usd))
            elif d["kind"] == "Withdrawal":
                rows.append((ts, "withdraw", usd))
        else:
            if d["kind"] != "Transfer":
                continue
            if d["dst"] == h and d["src"] != h:
                rows.append((ts, "deposit", usd))
            elif d["src"] == h and d["dst"] != h:
                rows.append((ts, "withdraw", usd))
    df = pd.DataFrame(rows, columns=["timestamp", "direction", "amount_usd"])
    return df


def analyse_events(events: pd.DataFrame, start_reserve: float | None = None,
                   consecutive: int = 3, coverage_threshold: float = 7.0) -> dict:
    """analyse() for an event DataFrame already in the flow shape."""
    if events.empty:
        raise ValueError("no matching events in the window")
    return analyse(events, start_reserve, consecutive, coverage_threshold)
