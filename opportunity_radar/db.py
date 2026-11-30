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


def connect(path: Path | str = DB_PATH) -> sqlite3.Connection:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def upsert(conn: sqlite3.Connection, item: dict, score: float, reasons: list[str],
           now: int | None = None) -> bool:
    """Insert or refresh one item. Returns True when the item is net-new (first seen)."""
    now = now or int(time.time())
    existing = conn.execute("SELECT 1 FROM opportunities WHERE source=? AND external_id=?",
                            (item["source"], item["external_id"])).fetchone()
    conn.execute(
        "INSERT INTO opportunities (source, external_id, title, url, summary, published_at,"
        " first_seen, last_seen, score, reasons_json) VALUES (?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(source, external_id) DO UPDATE SET last_seen=excluded.last_seen,"
        " score=excluded.score, reasons_json=excluded.reasons_json, title=excluded.title,"
        " url=excluded.url, summary=excluded.summary",
        (item["source"], item["external_id"], item["title"], item.get("url"),
         item.get("summary"), item.get("published_at"), now, now, score, json.dumps(reasons)))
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
