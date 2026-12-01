"""SQLite persistence for opportunities (data/opportunity_radar.db), deduplicated by source + external_id."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DB_PATH = ROOT / "data" / "opportunity_radar.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS opportunities (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT,
    summary       TEXT,
    published_at  INTEGER,
    first_seen    INTEGER NOT NULL,
    last_seen     INTEGER NOT NULL,
    score         REAL,
    reasons_json  TEXT,
    UNIQUE (source, external_id)
);
CREATE INDEX IF NOT EXISTS ix_opp_score ON opportunities (score DESC);
"""


def migrate(conn: sqlite3.Connection) -> None:
    """Add listed_at to databases created before it existed. Backfill DefiLlama rows from
    published_at, which already holds listedAt for protocols."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}
    if "listed_at" not in cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN listed_at INTEGER")
        conn.execute("UPDATE opportunities SET listed_at = published_at"
                     " WHERE source = 'defillama_protocols'")
        conn.commit()
    if "item_json" not in cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN item_json TEXT")
        conn.commit()


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    migrate(conn)
    return conn


def upsert(conn: sqlite3.Connection, item: dict, score: float, reasons: list[str],
           now: int | None = None) -> bool:
    """Insert or refresh one item. Returns True when the item is net-new (first seen)."""
    now = now or int(time.time())
    existing = conn.execute("SELECT 1 FROM opportunities WHERE source=? AND external_id=?",
                            (item["source"], item["external_id"])).fetchone()
    # listed_at: the source's listedAt when present, otherwise the first time we saw the item.
    # It is set once and never overwritten by later scans (COALESCE keeps the stored value).
    listed_at = None
    if item["source"] == "defillama_protocols":
        listed_at = item.get("listed_at") or now
    conn.execute(
        "INSERT INTO opportunities (source, external_id, title, url, summary, published_at,"
        " first_seen, last_seen, score, reasons_json, listed_at, item_json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(source, external_id) DO UPDATE SET last_seen=excluded.last_seen,"
        " score=excluded.score, reasons_json=excluded.reasons_json, title=excluded.title,"
        " url=excluded.url, summary=excluded.summary,"
        " listed_at=COALESCE(opportunities.listed_at, excluded.listed_at),"
        " item_json=excluded.item_json",
        (item["source"], item["external_id"], item["title"], item.get("url"),
         item.get("summary"), item.get("published_at"), now, now, score, json.dumps(reasons),
         listed_at, json.dumps(item, default=str)))
    conn.commit()
    return existing is None


def top_recent(conn: sqlite3.Connection, min_score: float, limit: int = 25,
               since: int | None = None) -> list[dict]:
    sql = "SELECT * FROM opportunities WHERE score >= ?"
    params: list = [min_score]
    if since is not None:
        sql += " AND last_seen >= ?"
        params.append(since)
    sql += " ORDER BY score DESC, published_at DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in conn.execute(sql, params).fetchall()]
