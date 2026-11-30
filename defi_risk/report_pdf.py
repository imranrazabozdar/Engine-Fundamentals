"""Pure-Python PDF report (fpdf2) built from data/defi_risk.db.

Sections: executive summary, qualifying pools, shadow-tracker performance and alerts,
contract audit findings. Text is reduced to ASCII because fpdf2's built-in fonts are Latin-1.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from fpdf import FPDF

from . import launch_scanner as ls
from . import shadow
from .report_html import _latest_audits, _latest_pools

RUG_LP_PCT = 20.0


def ascii_text(v, limit: int = 120) -> str:
    s = "" if v is None else str(v)
    s = s.encode("ascii", "replace").decode("ascii")
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _num(v, digits=0) -> str:
    if v is None:
        return "n/a"
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return ascii_text(v)


def _pct(v) -> str:
    return "n/a" if v is None else f"{float(v):.2f}%"


def shadow_alerts(conn) -> list[dict]:
    """Tracked pools whose latest followup shows a rug (LP below threshold, honeypot flip)
    or a tax or honeypot change."""
    out = []
    for r in shadow.summary(conn):
        if r["followups"] == 0:
            continue
        rugged = (r["lp_retention_pct"] is not None and r["lp_retention_pct"] < RUG_LP_PCT) \
            or r["honeypot_changed"] == 1
        flipped = r["tax_changed"] == 1 or r["honeypot_changed"] == 1
        if rugged or flipped:
            out.append({**r, "rugged": bool(rugged), "flipped": bool(flipped)})
    return out


def snapshot_stats(conn) -> dict:
    pools = _latest_pools(conn)
    qualifying = [p for p in pools if ls.reject_code(dict(p)) is None]
    audits = _latest_audits(conn)
    return {
        "pools_total": len(pools),
        "pools_qualifying": len(qualifying),
        "audits": len(audits),
        "high_risk_audits": sum(1 for a in audits if (a["risk_score"] or 0) > 50),
        "shadow": shadow.summary_metrics(conn),
        "alerts": shadow_alerts(conn),
    }


class _Report(FPDF):
    def header(self):
        self.set_font("Helvetica", "B", 9)
        self.set_text_color(90, 90, 90)
        self.cell(0, 6, "DeFi risk report", align="L")
        self.ln(4)
        self.set_text_color(0, 0, 0)

    def footer(self):
        self.set_y(-12)
        self.set_font("Helvetica", "", 8)
        self.set_text_color(120, 120, 120)
        self.cell(0, 6, f"page {self.page_no()}", align="C")
        self.set_text_color(0, 0, 0)

    def section(self, title: str):
        self.ln(3)
        self.set_font("Helvetica", "B", 13)
        self.cell(0, 8, ascii_text(title, 100), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 9)

    def table(self, headers: list[str], widths: list[float], rows: list[list[str]]):
        self.set_font("Helvetica", "B", 8)
        self.set_fill_color(230, 230, 230)
        for h, w in zip(headers, widths):
            self.cell(w, 6, ascii_text(h, 30), border=1, fill=True)
        self.ln()
        self.set_font("Helvetica", "", 7.5)
        if not rows:
            self.cell(sum(widths), 6, "none", border=1, new_x="LMARGIN", new_y="NEXT")
            return
        for row in rows:
            for val, w in zip(row, widths):
                self.cell(w, 5.5, ascii_text(val, 60), border=1)
            self.ln()


RADAR_DB = Path(__file__).resolve().parents[1] / "data" / "opportunity_radar.db"
RADAR_WINDOW_DAYS = 7
RADAR_TOP_N = 15


def radar_items(path: Path | str | None = None, now: int | None = None) -> list[dict] | None:
    """Top recent radar items, or None when the radar database does not exist yet.

    Opened read-only, so building the report never creates or changes the radar database.
    """
    path = Path(path) if path else RADAR_DB
    if not path.is_file():
        return None
    now = now or int(time.time())
    since = now - RADAR_WINDOW_DAYS * 86400
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT source, title, url, score, published_at, reasons_json FROM opportunities"
            " WHERE last_seen >= ? AND score > 0 ORDER BY score DESC, published_at DESC LIMIT ?",
            (since, RADAR_TOP_N)).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()
    return [dict(r) for r in rows]


def _date(ts) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def build_pdf_bytes(conn, generated_at: int | None = None, radar_db: Path | str | None = None) -> bytes:
    stats = snapshot_stats(conn)
    sh = stats["shadow"]
    ts = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(generated_at or time.time()))
    pdf = _Report(orientation="L", format="A4")
    pdf.set_auto_page_break(auto=True, margin=14)
    pdf.set_margins(10, 10, 10)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 10, "DeFi risk report", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 9)
    pdf.cell(0, 6, f"Generated {ts}. Triage output, not investment advice.", new_x="LMARGIN", new_y="NEXT")

    pdf.section("1. Executive summary")
    summary = [
        ["Pools in database", str(stats["pools_total"])],
        ["Qualifying pools (LP >= 15k USD, LP/MCap >= 0.05, GoPlus data present)", str(stats["pools_qualifying"])],
        ["Contract audits", str(stats["audits"])],
        ["High-risk contract audits (score > 50)", str(stats["high_risk_audits"])],
        ["Tracked pools (shadow)", str(sh["tracked_pools"])],
        ["Active pools (LP >= 50%)", _pct(sh["active_pct"])],
        ["Rugged or drained (LP < 20% or honeypot flip)", _pct(sh["rugged_pct"])],
        ["Median / mean price return since entry", f"{_pct(sh['median_return_pct'])} / {_pct(sh['mean_return_pct'])}"],
        ["Pools with honeypot or tax flips", str(sh["flip_pools"])],
        ["Active alerts", str(len(stats["alerts"]))],
    ]
    pdf.table(["Metric", "Value"], [120, 60], summary)

    pdf.section("2. Qualifying pools")
    rows = []
    for p in _latest_pools(conn):
        code = ls.reject_code(dict(p))
        if code is not None:
            continue
        rows.append([p["token_address"], p["chain"], p["pool_type"] or "n/a",
                     _num(p["lp_usd"]), _num(p["market_cap_usd"]),
                     "n/a" if p["lp_to_mcap_ratio"] is None else f"{p['lp_to_mcap_ratio']:.4f}",
                     _pct(p["sell_tax_pct"]),
                     "yes" if p["is_honeypot"] == 1 else ("no" if p["is_honeypot"] == 0 else "n/a"),
                     "yes" if p["is_mintable"] == 1 else ("no" if p["is_mintable"] == 0 else "n/a")])
    pdf.table(["Token", "Chain", "DEX", "LP USD", "Mkt cap USD", "LP/MCap", "Sell tax",
               "Honeypot", "Mintable"],
              [70, 14, 26, 30, 34, 22, 22, 22, 22], rows[:60])

    pdf.section("3. Shadow tracker performance and alerts")
    alert_rows = []
    for a in stats["alerts"][:40]:
        why = []
        if a["rugged"]:
            why.append("LP drop or honeypot")
        if a["tax_changed"] == 1:
            why.append("tax change")
        alert_rows.append([a["token_address"], a["chain"], _pct(a["price_change_pct"]),
                           _pct(a["lp_retention_pct"]), ", ".join(why)])
    pdf.table(["Token", "Chain", "Price chg", "LP kept", "Alert reason"],
              [80, 16, 30, 30, 90], alert_rows)
    pdf.ln(2)
    pdf.set_font("Helvetica", "", 8)
    pdf.multi_cell(0, 4, ascii_text(
        "Shadow observations are forward snapshots. Price change is measured from the first "
        "snapshot. A few minutes of tracking says little about performance. Treat these figures as "
        "monitoring, not evidence of edge.", 600))

    radar = radar_items(radar_db, generated_at)
    pdf.section("5. Top Global Opportunities ($0-$50 Radar)")
    if radar is None:
        pdf.set_font("Helvetica", "", 9)
        pdf.multi_cell(0, 5, "Radar not run yet: data/opportunity_radar.db not found. Run "
                             "python -m opportunity_radar.cli scan to include this section.")
    else:
        pdf.set_font("Helvetica", "", 8)
        pdf.multi_cell(0, 4, ascii_text(
            f"Items seen in the last {RADAR_WINDOW_DAYS} days, highest score first. Scores are "
            "rule-based triage (freshness, low entry capital, verifiable funding or liquidity). "
            "Spam-filtered items score 0. Not investment advice.", 500))
        rrows = [[f"{r['score']:.0f}", r["source"], _date(r["published_at"]),
                  r["title"], r["url"] or "n/a"] for r in radar]
        pdf.table(["Score", "Source", "Published", "Title", "Link"],
                  [14, 40, 22, 110, 92], rrows)

    pdf.section("4. Contract audit findings")
    crow = []
    for a in _latest_audits(conn):
        verified = "yes" if a["is_verified"] else ("no" if a["is_verified"] == 0 else "n/a")
        crow.append([a["name"] or "unnamed", a["address"], a["chain"], verified,
                     a["yield_mechanism"] or "n/a", _num(a["risk_score"]),
                     ascii_text(a["admin_privileges_json"] or "{}", 80)])
    pdf.table(["Name", "Address", "Chain", "Verified", "Yield mechanism", "Score", "Admin controls"],
              [36, 70, 14, 16, 60, 14, 80], crow[:60])
    return bytes(pdf.output())


def build_pdf(conn, out_path: Path | str, radar_db: Path | str | None = None) -> Path:
    data = build_pdf_bytes(conn, radar_db=radar_db)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out
