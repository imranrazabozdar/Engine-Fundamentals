"""Leaderboard snapshot, candidate pre-filter, HFT early exit, fills and funding."""
from __future__ import annotations

import logging
import sqlite3

import pandas as pd

from . import config, storage
from .hl_api import HyperliquidClient, iter_user_funding

log = logging.getLogger(__name__)

LB_COLUMNS = ["fetched_at", "eth_address", "display_name", "account_value",
              "all_time_pnl", "all_time_roi", "month_pnl", "month_vlm",
              "week_pnl", "day_pnl"]
FILL_COLUMNS = ["user", "tid", "coin", "px", "sz", "side", "dir", "time",
                "closed_pnl", "fee", "oid", "hash"]
FUNDING_COLUMNS = ["user", "time", "coin", "usdc", "szi", "funding_rate"]
MS_PER_DAY = 86_400_000


def _window(perf: list, name: str) -> dict:
    for key, values in perf:
        if key == name:
            return values
    return {}


def snapshot_leaderboard(conn: sqlite3.Connection, client: HyperliquidClient) -> None:
    """Store every leaderboard row (47k+) for the current snapshot."""
    rows = client.leaderboard()
    fetched_at = storage.now_ms()
    records = []
    for r in rows:
        perf = r.get("windowPerformances", [])
        all_time = _window(perf, "allTime")
        month = _window(perf, "month")
        records.append((
            fetched_at,
            r["ethAddress"].lower(),
            r.get("displayName"),
            float(r.get("accountValue") or 0),
            float(all_time.get("pnl") or 0),
            float(all_time.get("roi") or 0),
            float(month.get("pnl") or 0),
            float(month.get("vlm") or 0),
            float(_window(perf, "week").get("pnl") or 0),
            float(_window(perf, "day").get("pnl") or 0),
        ))
    with storage.transaction(conn):
        storage.upsert(conn, "leaderboard", LB_COLUMNS, records)
    log.info("Leaderboard: %d wallets stored", len(records))


def select_candidates(conn: sqlite3.Connection,
                      n: int = config.CANDIDATE_WALLETS) -> list[str]:
    """Pre-filter the latest leaderboard snapshot, then take the top n by all-time PnL.

    Keeps wallets with account_value >= MIN_ACCOUNT_VALUE, positive 30-day PnL,
    and 30-day volume / account_value <= MAX_VOLUME_TO_EQUITY.
    """
    df = pd.read_sql_query(
        "SELECT eth_address, account_value, month_pnl, month_vlm, all_time_pnl "
        "FROM leaderboard WHERE fetched_at = (SELECT MAX(fetched_at) FROM leaderboard)",
        conn)
    eq = df["account_value"]
    mask = (
        (eq >= config.MIN_ACCOUNT_VALUE)
        & (df["month_pnl"] > 0)
        & (eq > 0)
        & (df["month_vlm"].fillna(0) / eq.where(eq > 0) <= config.MAX_VOLUME_TO_EQUITY)
    )
    matches = df[mask].sort_values("all_time_pnl", ascending=False)
    log.info("Pre-filter: %d wallets match; taking top %d", len(matches), n)
    return matches["eth_address"].head(n).tolist()


def _is_hft(conn: sqlite3.Connection, address: str) -> bool:
    row = conn.execute("SELECT is_hft FROM wallets WHERE address = ?", (address,)).fetchone()
    return bool(row and row[0])


def _mark_wallet(conn: sqlite3.Connection, address: str, is_hft: bool) -> None:
    conn.execute("INSERT OR REPLACE INTO wallets (address, is_hft, updated_at) VALUES (?, ?, ?)",
                 (address, int(is_hft), storage.now_ms()))
    conn.commit()


def fetch_wallet_fills(conn: sqlite3.Connection, client: HyperliquidClient,
                       address: str, since_ms: int) -> int | None:
    """Fetch fills for one wallet, resuming from the stored cursor.

    Early exit: on a fresh wallet, if the first page (up to 2000 fills) spans
    less than HFT_MIN_SPAN_DAYS, the wallet is flagged is_hft and pagination stops.
    Returns the number of new fills, or None if the wallet was flagged HFT.
    """
    state_key = f"fills_cursor:{address}"
    stored = storage.get_state(conn, state_key)
    fresh = stored is None
    start = int(stored) if stored is not None else since_ms
    min_span = config.HFT_MIN_SPAN_DAYS * MS_PER_DAY

    total = 0
    for page_no, page in enumerate(client.iter_user_fills(address, start)):
        if fresh and page_no == 0:
            span = max(f["time"] for f in page) - min(f["time"] for f in page)
            if span < min_span:
                _mark_wallet(conn, address, True)
                log.info("%s flagged HFT (first %d fills span %.2f days)",
                         address, len(page), span / MS_PER_DAY)
                return None
        rows = [(address, f["tid"], f["coin"], float(f["px"]), float(f["sz"]),
                 f["side"], f.get("dir"), f["time"], float(f.get("closedPnl") or 0),
                 float(f.get("fee") or 0), f.get("oid"), f.get("hash"))
                for f in page]
        with storage.transaction(conn):
            total += storage.upsert(conn, "fills", FILL_COLUMNS, rows)
        storage.set_state(conn, state_key, max(f["time"] for f in page) + 1)
    _mark_wallet(conn, address, False)
    return total


def fetch_wallet_funding(conn: sqlite3.Connection, client: HyperliquidClient,
                         address: str, since_ms: int) -> int:
    """Funding payments for a wallet, resuming from the stored cursor."""
    key = f"funding_user_cursor:{address}"
    start = int(storage.get_state(conn, key, since_ms))
    total = 0
    for page in iter_user_funding(client, address, start):
        rows = [(address, r["time"], r["delta"]["coin"], float(r["delta"]["usdc"]),
                 float(r["delta"].get("szi") or 0), float(r["delta"].get("fundingRate") or 0))
                for r in page]
        with storage.transaction(conn):
            total += storage.upsert(conn, "user_funding", FUNDING_COLUMNS, rows)
        storage.set_state(conn, key, max(r["time"] for r in page) + 1)
    return total


def _backfill_hft_flag(conn: sqlite3.Connection, address: str) -> None:
    """Wallets fetched before the HFT check existed: apply the same rule to stored fills."""
    row = conn.execute("SELECT 1 FROM wallets WHERE address = ?", (address,)).fetchone()
    if row:
        return
    span = conn.execute(
        "SELECT MAX(time) - MIN(time) FROM (SELECT time FROM fills WHERE user = ? "
        "ORDER BY time LIMIT ?)", (address, config.FILLS_PAGE_LIMIT)).fetchone()[0]
    if span is not None:
        _mark_wallet(conn, address, span < config.HFT_MIN_SPAN_DAYS * MS_PER_DAY)


def ingest_wallets(conn: sqlite3.Connection, client: HyperliquidClient,
                   history_days: int = config.HISTORY_DAYS) -> list[str]:
    """Run the full wallet pipeline. Returns the non-HFT wallets that were kept."""
    snapshot_leaderboard(conn, client)
    candidates = select_candidates(conn)
    since = storage.now_ms() - history_days * MS_PER_DAY
    kept = []
    for i, addr in enumerate(candidates, 1):
        _backfill_hft_flag(conn, addr)
        if _is_hft(conn, addr):
            continue
        n = fetch_wallet_fills(conn, client, addr, since)
        if n is None:
            continue
        kept.append(addr)
        f = fetch_wallet_funding(conn, client, addr, since)
        log.info("[%d/%d] %s: %d new fills, %d funding rows",
                 i, len(candidates), addr, n, f)
    log.info("Wallets kept (non-HFT): %d of %d candidates", len(kept), len(candidates))
    return kept
