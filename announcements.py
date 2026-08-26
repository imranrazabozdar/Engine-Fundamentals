"""
PSX company announcements scraper.

This is the highest-value stream in the system — it is primary source. Everything
in the news pipeline is journalists writing about what appears here first.

Endpoints (verified to exist; DOM selectors below still need checking against the
live page, since the portal is JS-heavy and changes without notice):

  https://dps.psx.com.pk/announcements/companies      company announcements
  https://dps.psx.com.pk/announcements                all announcement types
  https://dps.psx.com.pk/financial-reports            quarterly/annual reports
  https://dps.psx.com.pk/company/{TICKER}             per-company page
  https://www.psx.com.pk/psx/announcement/financial-announcements

The listing format on the main site is:  TICKER · HH:MM:SS-Title
e.g.  NESTLE · 14:21:30-Financial Results For The Quarter Ended 2026-06-30

Run:  python -m psxwatch.announcements
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

from .ingest import db

BASE = "https://dps.psx.com.pk"
LISTING = f"{BASE}/announcements/companies"
PDF_DIR = Path("filings")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; psxwatch/0.1; research use)",
    "Accept": "text/html,application/xhtml+xml,application/pdf",
}

ANNOUNCE_SCHEMA = """
CREATE TABLE IF NOT EXISTS announcements (
    id          TEXT PRIMARY KEY,
    ticker      TEXT,
    title       TEXT,
    category    TEXT,
    posted      TEXT,
    pdf_url     TEXT,
    local_path  TEXT,
    period_hint TEXT,
    processed   INTEGER DEFAULT 0,
    seen_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_ann_tick ON announcements(ticker);
CREATE INDEX IF NOT EXISTS idx_ann_cat  ON announcements(category);
"""


# ------------------------------------------------------------- classification

# A board-meeting NOTICE announces that results are coming; it contains no
# results. Its title still says "financial results", so it must be caught before
# the results rule or the pipeline will try to extract a statement from a
# one-paragraph notice and burn tokens producing nothing.
BOARD_NOTICE = re.compile(
    r"(notice of|intimation of).{0,60}board meeting"
    r"|board meeting (for|to)\b"
    r"|board meeting (will be|is scheduled|has been (scheduled|convened))",
    re.IGNORECASE)

CATEGORY_RULES = [
    # (category, regex, is_financial_statement)
    ("financial_results", r"financial (result|statement)s?|accounts for the|"
                          r"quarter ended|half year ended|year ended", True),
    ("board_meeting",     r"notice of .*board meeting|board meeting (for|to)", False),
    ("dividend_payout",   r"dividend|bonus|right (share|issue)|payout", False),
    ("material_info",     r"material information|price sensitive", False),
    ("director_dealing",  r"disclosure of interest|substantial shareholder|"
                          r"u/c 5\.6\.1", False),
    ("corporate_action",  r"merger|acquisition|scheme of arrangement|de-?listing|"
                          r"buy-?back|capital restructur", False),
    ("briefing",          r"corporate briefing|analyst briefing|cbs", False),
    ("agm",               r"\bagm\b|\beogm\b|annual general|extraordinary general", False),
    ("clarification",     r"clarification|rebuttal|media report", False),
    ("credit_rating",     r"credit rating|entity rating|rating (upgrade|downgrade)", False),
    ("production",        r"plant (shut|shutdown|closure|restart)|production (halt|resum)|"
                          r"turnaround|force majeure", False),
]


def classify(title: str) -> tuple[str, bool]:
    t = title.lower()
    # Precedence: a notice about a future meeting is never a results filing,
    # even though its title contains "financial results".
    if BOARD_NOTICE.search(title):
        return "board_meeting", False
    for cat, pat, is_fs in CATEGORY_RULES:
        if re.search(pat, t):
            return cat, is_fs
    return "other", False


PERIOD_PAT = re.compile(
    r"(quarter|half[- ]year|nine months?|year)\s+ended\s+"
    r"(\d{4}-\d{2}-\d{2}|\w+\s+\d{1,2},?\s+\d{4}|\d{1,2}\s+\w+\s+\d{4})",
    re.IGNORECASE)


def period_hint(title: str) -> str:
    m = PERIOD_PAT.search(title)
    return m.group(0) if m else ""


def months_from_hint(hint: str) -> int:
    h = hint.lower()
    if "nine month" in h:
        return 9
    if "half" in h:
        return 6
    if "quarter" in h:
        return 3
    if "year ended" in h:
        return 12
    return 6


# ------------------------------------------------------------------ scraping

def fetch_listing(session: requests.Session, url: str = LISTING) -> list[dict]:
    """
    Parse the announcements listing.

    NOTE: the portal renders much of this client-side. If this returns nothing,
    the page is JS-driven and you need either (a) the underlying JSON/XHR
    endpoint visible in browser devtools' Network tab — much preferred — or
    (b) Playwright. Do not fight the HTML; find the XHR.
    """
    r = session.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")

    rows = []
    for tr in soup.select("table tr"):
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(cells) < 2:
            continue
        link = tr.find("a", href=True)
        pdf = urljoin(BASE, link["href"]) if link else ""

        # Heuristic column mapping — verify against the live table.
        ticker = next((c for c in cells if re.fullmatch(r"[A-Z]{2,12}", c)), "")
        title = max(cells, key=len)
        if not ticker or len(title) < 10:
            continue

        cat, _ = classify(title)
        rows.append({
            "ticker": ticker,
            "title": title,
            "category": cat,
            "posted": datetime.now(timezone.utc).isoformat(),
            "pdf_url": pdf,
            "period_hint": period_hint(title),
        })
    return rows


def download_pdf(session: requests.Session, url: str, aid: str) -> str:
    PDF_DIR.mkdir(exist_ok=True)
    path = PDF_DIR / f"{aid}.pdf"
    if path.exists():
        return str(path)
    r = session.get(url, headers=HEADERS, timeout=60)
    r.raise_for_status()
    if not r.content.startswith(b"%PDF"):
        return ""  # portal returned an HTML interstitial, not the file
    path.write_bytes(r.content)
    return str(path)


def run(only_financials: bool = True) -> None:
    con = db()
    con.executescript(ANNOUNCE_SCHEMA)
    session = requests.Session()

    try:
        rows = fetch_listing(session)
    except Exception as exc:  # noqa: BLE001
        print(f"Listing fetch failed: {type(exc).__name__}: {exc}")
        print("If this is a parse issue rather than a network issue, open the page "
              "in a browser, watch the Network tab, and use the XHR endpoint.")
        return

    print(f"{len(rows)} announcements parsed")
    now = datetime.now(timezone.utc).isoformat()
    new = 0

    for a in rows:
        _, is_fs = classify(a["title"])
        if only_financials and not is_fs:
            continue
        aid = hashlib.sha1(
            (a["ticker"] + a["title"] + a["pdf_url"]).encode()).hexdigest()[:16]
        local = ""
        if a["pdf_url"]:
            try:
                local = download_pdf(session, a["pdf_url"], aid)
                time.sleep(1.0)  # be polite to the exchange's servers
            except Exception as exc:  # noqa: BLE001
                print(f"  ! pdf {a['ticker']}: {exc}")
        try:
            con.execute(
                "INSERT INTO announcements (id, ticker, title, category, posted, "
                "pdf_url, local_path, period_hint, seen_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (aid, a["ticker"], a["title"], a["category"], a["posted"],
                 a["pdf_url"], local, a["period_hint"], now))
            new += 1
            print(f"  + {a['ticker']:10} {a['title'][:60]}")
        except sqlite3.IntegrityError:
            pass

    con.commit()
    con.close()
    print(f"Stored {new} new financial-results announcements.")


if __name__ == "__main__":
    run()
