"""Candles, funding history and open-interest snapshots for the tracked coins."""
from __future__ import annotations

import logging
import sqlite3

from . import config, storage
from .hl_api import HyperliquidClient, iter_paginated_candles, iter_paginated_funding

log = logging.getLogger(__name__)

INTERVAL_MS = {"1h": 3_600_000, "4h": 14_400_000}
CANDLE_COLUMNS = ["coin", "interval", "t", "o", "h", "l", "c", "v", "n"]
FUNDING_COLUMNS = ["coin", "time", "rate", "premium"]
OI_COLUMNS = ["coin", "ts", "open_interest", "mark_px", "oracle_px", "funding"]


def ingest_candles(conn: sqlite3.Connection, client: HyperliquidClient,
                   coins=config.COINS, intervals=config.INTERVALS,
                   history_days: int = config.HISTORY_DAYS) -> None:
    end = storage.now_ms()
    default_start = end - history_days * 86_400_000
    for coin in coins:
        for interval in intervals:
            key = f"candles_cursor:{coin}:{interval}"
            start = int(storage.get_state(conn, key, default_start))
            count = 0
            for page in iter_paginated_candles(client, coin, interval, start, end):
                rows = [(c["s"], c["i"], c["t"], float(c["o"]), float(c["h"]),
                         float(c["l"]), float(c["c"]), float(c["v"]), c["n"])
                        for c in page]
                with storage.transaction(conn):
                    count += storage.upsert(conn, "candles", CANDLE_COLUMNS, rows)
                storage.set_state(conn, key, max(c["t"] for c in page) + 1)
            log.info("%s %s: %d candles stored", coin, interval, count)


def ingest_funding(conn: sqlite3.Connection, client: HyperliquidClient,
                   coins=config.COINS, history_days: int = config.HISTORY_DAYS) -> None:
    end = storage.now_ms()
    default_start = end - history_days * 86_400_000
    for coin in coins:
        key = f"funding_cursor:{coin}"
        start = int(storage.get_state(conn, key, default_start))
        count = 0
        for page in iter_paginated_funding(client, coin, start, end):
            rows = [(r["coin"], r["time"], float(r["fundingRate"]), float(r.get("premium") or 0))
                    for r in page]
            with storage.transaction(conn):
                count += storage.upsert(conn, "funding", FUNDING_COLUMNS, rows)
            storage.set_state(conn, key, max(r["time"] for r in page) + 1)
        log.info("%s funding: %d rows stored", coin, count)


def snapshot_open_interest(conn: sqlite3.Connection, client: HyperliquidClient,
                           coins=config.COINS) -> None:
    """Record the current open interest. Run on a schedule to build OI history."""
    meta, ctxs = client.meta_and_asset_ctxs()
    names = [u["name"] for u in meta["universe"]]
    ts = storage.now_ms()
    rows = []
    for name, ctx in zip(names, ctxs):
        if name not in coins:
            continue
        rows.append((name, ts, float(ctx.get("openInterest") or 0),
                     float(ctx.get("markPx") or 0), float(ctx.get("oraclePx") or 0),
                     float(ctx.get("funding") or 0)))
    with storage.transaction(conn):
        storage.upsert(conn, "open_interest", OI_COLUMNS, rows)
    log.info("Open interest snapshot stored for %d coins", len(rows))
