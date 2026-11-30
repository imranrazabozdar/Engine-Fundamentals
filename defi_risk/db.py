"""SQLite storage for the defi_risk module (data/defi_risk.db).

Follows the repo convention: stdlib sqlite3, CREATE TABLE IF NOT EXISTS, data/ is gitignored.
"""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
DB_PATH = DATA_DIR / "defi_risk.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS contract_audits (
    address              TEXT NOT NULL,
    chain                TEXT NOT NULL,
    name                 TEXT,
    is_verified          INTEGER,
    yield_mechanism      TEXT,
    risk_score           REAL,
    admin_privileges_json TEXT,
    audited_at           INTEGER NOT NULL,
    PRIMARY KEY (address, chain, audited_at)
);
CREATE TABLE IF NOT EXISTS tvl_flows (
    protocol_address     TEXT NOT NULL,
    date                 TEXT NOT NULL,
    daily_inflow         REAL,
    daily_outflow        REAL,
    net_flow             REAL,
    cumulative_net       REAL,
    outflow_inflow_ratio REAL,
    PRIMARY KEY (protocol_address, date)
);
CREATE TABLE IF NOT EXISTS pool_metrics (
    token_address           TEXT NOT NULL,
    chain                   TEXT NOT NULL,
    pool_type               TEXT,
    lp_usd                  REAL,
    market_cap_usd          REAL,
    lp_to_mcap_ratio        REAL,
    top10_holder_pct        REAL,
    initial_block_cluster_pct REAL,
    sellable_verified       INTEGER,
    checked_at              INTEGER NOT NULL,
    PRIMARY KEY (token_address, chain, checked_at)
);
CREATE TABLE IF NOT EXISTS curve_models (
    token_address            TEXT,
    target_multiplier        REAL NOT NULL,
    required_inflow_usd      REAL,
    simulated_exit_slippage_pct REAL,
    timestamp                INTEGER NOT NULL,
    PRIMARY KEY (token_address, target_multiplier, timestamp)
);
"""


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def now() -> int:
    return int(time.time())


def save_audit(conn, rec: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO contract_audits VALUES (?,?,?,?,?,?,?,?)",
        (rec["address"], rec["chain"], rec.get("name"),
         None if rec.get("is_verified") is None else int(bool(rec["is_verified"])),
         rec.get("yield_mechanism"), rec.get("risk_score"),
         json.dumps(rec.get("admin_privileges", {})), rec.get("audited_at", now())))
    conn.commit()


def save_flows(conn, address: str, rows: list[dict]) -> int:
    conn.executemany(
        "INSERT OR REPLACE INTO tvl_flows VALUES (?,?,?,?,?,?,?)",
        [(address, r["date"], r["daily_inflow"], r["daily_outflow"], r["net_flow"],
          r["cumulative_net"], r["outflow_inflow_ratio"]) for r in rows])
    conn.commit()
    return len(rows)


def save_pool(conn, rec: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO pool_metrics VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rec["token_address"], rec["chain"], rec.get("pool_type"), rec.get("lp_usd"),
         rec.get("market_cap_usd"), rec.get("lp_to_mcap_ratio"), rec.get("top10_holder_pct"),
         rec.get("initial_block_cluster_pct"),
         None if rec.get("sellable_verified") is None else int(bool(rec["sellable_verified"])),
         rec.get("checked_at", now())))
    conn.commit()


def save_curve(conn, rec: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO curve_models VALUES (?,?,?,?,?)",
        (rec.get("token_address"), rec["target_multiplier"], rec.get("required_inflow_usd"),
         rec.get("simulated_exit_slippage_pct"), rec.get("timestamp", now())))
    conn.commit()
