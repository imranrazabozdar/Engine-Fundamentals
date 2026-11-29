"""Leaderboard snapshot and full fill history for the top wallets."""
from __future__ import annotations

import logging
import sqlite3

from . import config, storage
from .hl_api import HyperliquidClient

log = logging.getLogger(__name__)

LB_COLUMNS = ["fetched_at", "eth_address", "display_name", "account_value",
              "all_time_pnl", "all_time_roi", "month_pnl", "week_pnl", "day_pnl"]
FILL_COLUMNS = ["user", "tid", "coin", "px", "sz", "side", "dir", "time",
                "closed_pnl", "fee", "oid", "hash"]


def _window(perf: list, name: str) -> dict:
    for key, values in perf:
        if key == name:
            return values
    return {}


def snapshot_leaderboard(conn: sqlite3.Connection, client: HyperliquidClient) -> list[dict]:
    """Store the full leaderboard and return the top wallets by all-time PnL."""
    rows = client.leaderboard()
    fetched_at = storage.now_ms()
    records = []
    for r in rows:
        perf = r.get("windowPerformances", [])
        all_time = _window(perf, "allTime")
        records.append({
            "fetched_at": fetched_at,
            "eth_address": r["ethAddress"].lower(),
            "display_name": r.get("displayName"),
            "account_value": float(r.get("accountValue") or 0),
            "all_time_pnl": float(all_time.get("pnl") or 0),
            "all_time_roi": float(all_time.get("roi") or 0),
            "month_pnl": float(_window(perf, "month").get("pnl") or 0),
            "week_pnl": float(_window(perf, "week").get("pnl") or 0),
            "day_pnl": float(_window(perf, "day").get("pnl") or 0),
        })
    with storage.transaction(conn):
        storage.upsert(conn, "leaderboard", LB_COLUMNS,
                       [tuple(rec[c] for c in LB_COLUMNS) for rec in records])
    records.sort(key=lambda rec: rec["all_time_pnl"], reverse=True)
    log.info("Leaderboard: %d wallets stored", len(records))
    return records[:config.TOP_WALLETS]


def fetch_wallet_fills(conn: sqlite3.Connection, client: HyperliquidClient,
                       address: str, since_ms: int) -> int:
    """Fetch all fills for one wallet since `since_ms`. Resumes from last stored fill."""
    state_key = f"fills_cursor:{address}"
    start = int(storage.get_state(conn, state_key, since_ms))
    total = 0
    for page in client.iter_user_fills(address, start):
        rows = [(address, f["tid"], f["coin"], float(f["px"]), float(f["sz"]),
                 f["side"], f.get("dir"), f["time"], float(f.get("closedPnl") or 0),
                 float(f.get("fee") or 0), f.get("oid"), f.get("hash"))
                for f in page]
        with storage.transaction(conn):
            total += storage.upsert(conn, "fills", FILL_COLUMNS, rows)
        storage.set_state(conn, state_key, max(f["time"] for f in page) + 1)
    return total


def ingest_wallets(conn: sqlite3.Connection, client: HyperliquidClient,
                   history_days: int = config.HISTORY_DAYS) -> list[str]:
    top = snapshot_leaderboard(conn, client)
    since = storage.now_ms() - history_days * 86_400_000
    addresses = []
    for i, rec in enumerate(top, 1):
        addr = rec["eth_address"]
        addresses.append(addr)
        n = fetch_wallet_fills(conn, client, addr, since)
        log.info("[%d/%d] %s: %d new fills", i, len(top), addr, n)
    return addresses
