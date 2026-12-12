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
CREATE TABLE IF NOT EXISTS shadow_observations (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    token_address     TEXT NOT NULL,
    chain             TEXT NOT NULL,
    kind              TEXT NOT NULL,       -- 'entry' (first snapshot) or 'followup'
    ref_id            INTEGER,             -- entry row for followups
    observed_at       INTEGER NOT NULL,
    price_usd         REAL,
    lp_usd            REAL,
    market_cap_usd    REAL,
    is_honeypot       INTEGER,
    buy_tax_pct       REAL,
    sell_tax_pct      REAL,
    is_mintable       INTEGER,
    is_proxy          INTEGER,
    price_change_pct  REAL,
    lp_retention_pct  REAL,
    tax_changed       INTEGER,
    honeypot_changed  INTEGER
);
CREATE INDEX IF NOT EXISTS ix_shadow_token ON shadow_observations (token_address, chain, kind);
CREATE TABLE IF NOT EXISTS curve_models (
    token_address            TEXT,
    target_multiplier        REAL NOT NULL,
    required_inflow_usd      REAL,
    simulated_exit_slippage_pct REAL,
    timestamp                INTEGER NOT NULL,
    PRIMARY KEY (token_address, target_multiplier, timestamp)
);
"""


# Columns added after the first schema. Existing databases are migrated with ALTER TABLE.
POOL_EXTRA_COLUMNS = [
    ("lp_locked_pct", "REAL"),
    ("is_honeypot", "INTEGER"),
    ("buy_tax_pct", "REAL"),
    ("sell_tax_pct", "REAL"),
    ("is_mintable", "INTEGER"),
    ("is_proxy", "INTEGER"),
]
POOL_COLUMNS = ["token_address", "chain", "pool_type", "lp_usd", "market_cap_usd",
                "lp_to_mcap_ratio", "top10_holder_pct", "initial_block_cluster_pct",
                "sellable_verified", "checked_at"] + [c for c, _ in POOL_EXTRA_COLUMNS]


AUDIT_EXTRA_COLUMNS = [
    ("onchain_json", "TEXT"),          # owner, clone and proxy facts read from the chain
    ("adjusted_risk_score", "REAL"),   # static score minus controls the chain shows are unusable
]


def migrate(conn: sqlite3.Connection) -> list[str]:
    """Add any missing pool_metrics and contract_audits columns. Returns the names added."""
    added = []
    for table, extra in (("pool_metrics", POOL_EXTRA_COLUMNS),
                         ("contract_audits", AUDIT_EXTRA_COLUMNS)):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in extra:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
                added.append(name)
    if added:
        conn.commit()
    return added


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def now() -> int:
    return int(time.time())


def save_audit(conn, rec: dict) -> None:
    onchain = rec.get("onchain")
    conn.execute(
        "INSERT OR REPLACE INTO contract_audits (address, chain, name, is_verified,"
        " yield_mechanism, risk_score, admin_privileges_json, audited_at, onchain_json,"
        " adjusted_risk_score) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (rec["address"], rec["chain"], rec.get("name"),
         None if rec.get("is_verified") is None else int(bool(rec["is_verified"])),
         rec.get("yield_mechanism"), rec.get("risk_score"),
         json.dumps(rec.get("admin_privileges", {})), rec.get("audited_at", now()),
         None if onchain is None else json.dumps(onchain),
         rec.get("adjusted_risk_score")))
    conn.commit()


def update_onchain(conn, address: str, chain: str, audited_at: int,
                   onchain: dict, adjusted: float) -> None:
    """Attach on-chain context to an existing audit row (used to backfill older audits)."""
    conn.execute("UPDATE contract_audits SET onchain_json=?, adjusted_risk_score=?"
                 " WHERE address=? AND chain=? AND audited_at=?",
                 (json.dumps(onchain), adjusted, address, chain, audited_at))
    conn.commit()


def save_flows(conn, address: str, rows: list[dict]) -> int:
    conn.executemany(
        "INSERT OR REPLACE INTO tvl_flows VALUES (?,?,?,?,?,?,?)",
        [(address, r["date"], r["daily_inflow"], r["daily_outflow"], r["net_flow"],
          r["cumulative_net"], r["outflow_inflow_ratio"]) for r in rows])
    conn.commit()
    return len(rows)


def save_pool(conn, rec: dict) -> None:
    values = {
        "token_address": rec["token_address"], "chain": rec["chain"],
        "pool_type": rec.get("pool_type"), "lp_usd": rec.get("lp_usd"),
        "market_cap_usd": rec.get("market_cap_usd"),
        "lp_to_mcap_ratio": rec.get("lp_to_mcap_ratio"),
        "top10_holder_pct": rec.get("top10_holder_pct"),
        "initial_block_cluster_pct": rec.get("initial_block_cluster_pct"),
        "sellable_verified": None if rec.get("sellable_verified") is None
        else int(bool(rec["sellable_verified"])),
        "checked_at": rec.get("checked_at", now()),
        "lp_locked_pct": rec.get("lp_locked_pct"),
        "is_honeypot": _flag(rec.get("is_honeypot")),
        "buy_tax_pct": rec.get("buy_tax_pct"),
        "sell_tax_pct": rec.get("sell_tax_pct"),
        "is_mintable": _flag(rec.get("is_mintable")),
        "is_proxy": _flag(rec.get("is_proxy")),
    }
    cols = list(values)
    conn.execute(
        f"INSERT OR REPLACE INTO pool_metrics ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        [values[c] for c in cols])
    conn.commit()


def _flag(v):
    if v is None:
        return None
    return int(bool(v))


def save_curve(conn, rec: dict) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO curve_models VALUES (?,?,?,?,?)",
        (rec.get("token_address"), rec["target_multiplier"], rec.get("required_inflow_usd"),
         rec.get("simulated_exit_slippage_pct"), rec.get("timestamp", now())))
    conn.commit()


# Known synthetic rows. Live scan records (pool_metrics, live contract_audits, shadow_observations)
# are never matched by these rules.
DEMO_FLOW_ADDRESSES = ("0xDEMOPROTOCOL", "0x4200000000000000000000000000000000000006")


def reset_demo(conn: sqlite3.Connection, dry_run: bool = False) -> dict:
    """Delete synthetic and sample rows. Returns the count removed per table.

    Removed:
      contract_audits  local sample files (chain 'local', or an address that is a file path)
      tvl_flows        rows for the demo/sample addresses in DEMO_FLOW_ADDRESSES
      curve_models     rows with no token address (sim-curve runs made without --token)
    Kept: pool_metrics, live contract_audits, shadow_observations.
    """
    rules = {
        "contract_audits": (
            "chain = 'local' OR address LIKE '%/%' OR address LIKE '%.sol' OR address LIKE '%.json'",
            ()),
        "tvl_flows": (
            f"protocol_address IN ({','.join('?' * len(DEMO_FLOW_ADDRESSES))})",
            DEMO_FLOW_ADDRESSES),
        "curve_models": ("token_address IS NULL", ()),
    }
    counts = {}
    for table, (where, params) in rules.items():
        n = conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}", params).fetchone()[0]
        counts[table] = n
        if not dry_run and n:
            conn.execute(f"DELETE FROM {table} WHERE {where}", params)
    if not dry_run:
        conn.commit()
    return counts
