"""SQLite persistence plus Parquet export.

SQLite is the working store (idempotent upserts keyed by natural keys).
Parquet files are exported from SQLite for analysis tools.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

import pandas as pd

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS leaderboard (
    fetched_at      INTEGER NOT NULL,
    eth_address     TEXT    NOT NULL,
    display_name    TEXT,
    account_value   REAL,
    all_time_pnl    REAL,
    all_time_roi    REAL,
    month_pnl       REAL,
    month_vlm       REAL,
    week_pnl        REAL,
    day_pnl         REAL,
    PRIMARY KEY (fetched_at, eth_address)
);
CREATE TABLE IF NOT EXISTS wallets (
    address     TEXT PRIMARY KEY,
    is_hft      INTEGER NOT NULL DEFAULT 0,
    updated_at  INTEGER
);
CREATE TABLE IF NOT EXISTS user_funding (
    user        TEXT    NOT NULL,
    time        INTEGER NOT NULL,
    coin        TEXT    NOT NULL,
    usdc        REAL,
    szi         REAL,
    funding_rate REAL,
    PRIMARY KEY (user, time, coin)
);
CREATE TABLE IF NOT EXISTS fills (
    user        TEXT    NOT NULL,
    tid         INTEGER NOT NULL,
    coin        TEXT,
    px          REAL,
    sz          REAL,
    side        TEXT,
    dir         TEXT,
    time        INTEGER,
    closed_pnl  REAL,
    fee         REAL,
    oid         INTEGER,
    hash        TEXT,
    PRIMARY KEY (user, tid)
);
CREATE INDEX IF NOT EXISTS ix_fills_user_time ON fills (user, time);
CREATE TABLE IF NOT EXISTS candles (
    coin     TEXT    NOT NULL,
    interval TEXT    NOT NULL,
    t        INTEGER NOT NULL,
    o REAL, h REAL, l REAL, c REAL, v REAL, n INTEGER,
    PRIMARY KEY (coin, interval, t)
);
CREATE TABLE IF NOT EXISTS funding (
    coin      TEXT    NOT NULL,
    time      INTEGER NOT NULL,
    rate      REAL,
    premium   REAL,
    PRIMARY KEY (coin, time)
);
-- Open interest has no public history endpoint, so we snapshot it forward.
CREATE TABLE IF NOT EXISTS open_interest (
    coin        TEXT    NOT NULL,
    ts          INTEGER NOT NULL,
    open_interest REAL,
    mark_px     REAL,
    oracle_px   REAL,
    funding     REAL,
    PRIMARY KEY (coin, ts)
);
CREATE TABLE IF NOT EXISTS fetch_state (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
"""

PARQUET_TABLES = ["leaderboard", "fills", "candles", "funding", "open_interest"]


def now_ms() -> int:
    return int(time.time() * 1000)


def connect(path: Path = config.DB_PATH) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after a database was first created."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(leaderboard)")}
    if "month_vlm" not in cols:
        conn.execute("ALTER TABLE leaderboard ADD COLUMN month_vlm REAL")
        conn.commit()


@contextmanager
def transaction(conn: sqlite3.Connection):
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def upsert(conn: sqlite3.Connection, table: str, columns: list[str], rows) -> int:
    rows = list(rows)
    if not rows:
        return 0
    placeholders = ",".join("?" * len(columns))
    sql = f"INSERT OR REPLACE INTO {table} ({','.join(columns)}) VALUES ({placeholders})"
    conn.executemany(sql, rows)
    return len(rows)


def get_state(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM fetch_state WHERE key = ?", (key,)).fetchone()
    return row[0] if row else default


def set_state(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute("INSERT OR REPLACE INTO fetch_state (key, value) VALUES (?, ?)",
                 (key, str(value)))
    conn.commit()


def export_parquet(conn: sqlite3.Connection, out_dir: Path = config.PARQUET_DIR) -> dict[str, int]:
    """Write every core table to <out_dir>/<table>.parquet. Returns row counts."""
    out_dir.mkdir(parents=True, exist_ok=True)
    counts = {}
    for table in PARQUET_TABLES:
        df = pd.read_sql_query(f"SELECT * FROM {table}", conn)
        df.to_parquet(out_dir / f"{table}.parquet", index=False)
        counts[table] = len(df)
    return counts
