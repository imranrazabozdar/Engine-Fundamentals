"""
Ingestion: pull feeds -> dedupe -> entity-match -> store.

Run:  python -m psxwatch.ingest
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

import feedparser

from .sources import FEEDS, TIER_WEIGHT
from .universe import UNIVERSE, match_tokens

DB = "psxwatch.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS articles (
    id           TEXT PRIMARY KEY,   -- content hash
    source_id    TEXT,
    source_name  TEXT,
    tier         INTEGER,
    title        TEXT,
    summary      TEXT,
    url          TEXT,
    published    TEXT,               -- ISO8601 UTC
    fetched      TEXT,
    shingle      TEXT,               -- for near-dup detection
    dup_of       TEXT,               -- points at the canonical article id
    tickers      TEXT                -- comma-separated, from regex prematch
);
CREATE TABLE IF NOT EXISTS scores (
    article_id   TEXT,
    ticker       TEXT,
    direction    TEXT,     -- positive | negative | neutral | mixed
    magnitude    INTEGER,  -- 0..3
    horizon      TEXT,     -- immediate | weeks | quarters | years
    priced_in    TEXT,     -- likely | partly | unlikely
    mechanism    TEXT,     -- how it hits the P&L, in plain words
    evidence     TEXT,     -- quoted-from-article justification
    confidence   REAL,
    model        TEXT,
    scored_at    TEXT,
    PRIMARY KEY (article_id, ticker)
);
CREATE INDEX IF NOT EXISTS idx_pub ON articles(published);
CREATE INDEX IF NOT EXISTS idx_tick ON scores(ticker);
"""


def db() -> sqlite3.Connection:
    con = sqlite3.connect(DB)
    con.executescript(SCHEMA)
    return con


# --------------------------------------------------------------- fetching

def _fetch_one(feed: dict) -> list[dict]:
    """Parse a single RSS feed. Never raises — a dead feed must not kill the run."""
    out = []
    try:
        d = feedparser.parse(feed["url"])
        for e in d.entries[:60]:
            title = (e.get("title") or "").strip()
            summary = re.sub(r"<[^>]+>", " ", e.get("summary", ""))[:4000].strip()
            if not title:
                continue
            pub = None
            for key in ("published_parsed", "updated_parsed"):
                if e.get(key):
                    pub = datetime.fromtimestamp(time.mktime(e[key]), tz=timezone.utc)
                    break
            out.append({
                "source_id": feed["id"],
                "source_name": feed["name"],
                "tier": feed["tier"],
                "title": title,
                "summary": summary,
                "url": e.get("link", ""),
                "published": (pub or datetime.now(timezone.utc)).isoformat(),
            })
    except Exception as exc:  # noqa: BLE001
        print(f"  ! {feed['id']}: {type(exc).__name__}: {exc}")
    return out


def fetch_all(max_workers: int = 12) -> list[dict]:
    rss = [f for f in FEEDS if f["kind"] == "rss"]
    print(f"Fetching {len(rss)} RSS feeds...")
    items: list[dict] = []
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        for res in ex.map(_fetch_one, rss):
            items.extend(res)
    print(f"  -> {len(items)} raw items")
    return items


# ------------------------------------------------------------- dedupe

_WORD = re.compile(r"[a-z0-9]+")


def shingle(text: str, k: int = 5, n: int = 40) -> str:
    """
    Order-independent fingerprint of the first n k-word shingles.

    This is what stops the same APP/Reuters copy running through eight outlets
    from being counted as eight independent signals. Without it your sentiment
    score is really just a syndication-volume score.
    """
    words = _WORD.findall(text.lower())
    grams = {" ".join(words[i:i + k]) for i in range(max(0, len(words) - k + 1))}
    top = sorted(grams)[:n]
    return hashlib.sha1("|".join(top).encode()).hexdigest()


def jaccard(a: set, b: set) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def dedupe(items: list[dict], threshold: float = 0.55) -> list[dict]:
    """
    Mark near-duplicates. Canonical = lowest tier number (most primary source),
    tie-broken by earliest publication.
    """
    for it in items:
        it["_grams"] = set(_WORD.findall((it["title"] + " " + it["summary"]).lower()))
        it["shingle"] = shingle(it["title"] + " " + it["summary"])
        it["dup_of"] = None

    order = sorted(items, key=lambda x: (x["tier"], x["published"]))
    canon: list[dict] = []
    for it in order:
        hit = None
        for c in canon:
            if jaccard(it["_grams"], c["_grams"]) >= threshold:
                hit = c
                break
        if hit:
            it["dup_of"] = hit["id"]
        else:
            canon.append(it)
    dups = sum(1 for i in items if i["dup_of"])
    print(f"  -> {dups} near-duplicates collapsed, {len(canon)} unique stories")
    return items


# --------------------------------------------------- entity prematch

_PATTERNS = [
    (c.ticker, re.compile(r"\b(" + "|".join(re.escape(t) for t in match_tokens(c)) + r")\b",
                          re.IGNORECASE))
    for c in UNIVERSE
]


def prematch(text: str) -> list[str]:
    """
    Cheap regex prefilter. Deliberately HIGH RECALL / low precision — its only job
    is to avoid sending every article to the LLM. The LLM makes the final call on
    whether a company is genuinely implicated, and can return an empty list.
    """
    return [tick for tick, pat in _PATTERNS if pat.search(text)]


# --------------------------------------------------------------- store

def store(items: list[dict]) -> int:
    con = db()
    new = 0
    now = datetime.now(timezone.utc).isoformat()
    for it in items:
        text = it["title"] + " " + it["summary"]
        tickers = ",".join(prematch(text))
        try:
            con.execute(
                "INSERT INTO articles (id, source_id, source_name, tier, title, "
                "summary, url, published, fetched, shingle, dup_of, tickers) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (it["id"], it["source_id"], it["source_name"], it["tier"],
                 it["title"], it["summary"], it["url"], it["published"], now,
                 it["shingle"], it["dup_of"], tickers),
            )
            new += 1
        except sqlite3.IntegrityError:
            pass  # already seen
    con.commit()
    con.close()
    return new


def run() -> None:
    items = fetch_all()
    for it in items:
        it["id"] = hashlib.sha1(
            (it["url"] or it["title"]).encode()).hexdigest()[:16]
    items = dedupe(items)
    n = store(items)
    print(f"Stored {n} new articles.")


if __name__ == "__main__":
    run()
