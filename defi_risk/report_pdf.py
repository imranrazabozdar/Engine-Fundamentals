"""Pure-Python PDF report (fpdf2) built from data/defi_risk.db and data/opportunity_radar.db.

Sections, in order:
  1. Executive summary
  2. Qualifying pools
  3. Shadow tracker performance and alerts
  4. Contract audit findings
  5. Top Global Opportunities ($0-$50 Radar)

Text is reduced to Latin-1-safe ASCII before rendering, because fpdf2's built-in fonts only
cover Latin-1. Typographic punctuation is mapped to ASCII first, so no '?' artifacts appear
for dashes, quotes or ellipses.
"""
from __future__ import annotations

import json
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path

from fpdf import FPDF

from . import launch_scanner as ls
from . import shadow
from .report_html import _latest_audits, _latest_pools

RUG_LP_PCT = 20.0
HIGH_RISK_SCORE = 50
EVM_CHAINS = ("eth", "base", "bsc")
RADAR_DB = Path(__file__).resolve().parents[1] / "data" / "opportunity_radar.db"
RADAR_WINDOW_DAYS = 7
RADAR_TOP_N = 15
PROTOCOL_MAX_AGE_DAYS = 14  # DefiLlama listings older than this never appear as new launches

# Typographic characters mapped to plain ASCII before the Latin-1 fallback.
_PUNCT = {
    "—": "-", "–": "-", "−": "-",            # em dash, en dash, minus
    "‘": "'", "’": "'", "‚": "'", "′": "'",   # single quotes
    "“": '"', "”": '"', "„": '"', "″": '"',   # double quotes
    "…": "...", " ": " ", "•": "*",          # ellipsis, nbsp, bullet
}


def ascii_text(v, limit: int = 120) -> str:
    s = "" if v is None else str(v)
    for src, dst in _PUNCT.items():
        s = s.replace(src, dst)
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


def _date(ts) -> str:
    if not ts:
        return "unknown"
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")


def format_age(seconds: float) -> str:
    """Hours under 48h ('4h', '28h'), days after that ('5.2d')."""
    if seconds is None or seconds < 0:
        return "n/a"
    hours = seconds / 3600
    return f"{hours:.0f}h" if hours < 48 else f"{seconds / 86400:.1f}d"


def format_lp_kept(first_lp, current_lp) -> str:
    """Current LP as a percentage of the first observed LP ('98%')."""
    if first_lp is None or current_lp is None or first_lp <= 0:
        return "n/a"
    return f"{current_lp / first_lp * 100:.0f}%"


def pool_lifecycle(conn, now: int | None = None) -> dict:
    """Per (token, chain): first-seen time, age and LP kept, from pool_metrics history.

    pool_metrics gets a new row each time discovery re-checks a qualifying pool. The first row
    is the first snapshot. The latest row gives the current LP.
    """
    now = now or int(time.time())
    rows = conn.execute(
        "SELECT token_address, chain, checked_at, lp_usd FROM pool_metrics"
        " ORDER BY token_address, chain, checked_at").fetchall()
    out: dict = {}
    for r in rows:
        key = (r["token_address"], r["chain"])
        entry = out.setdefault(key, {"first_ts": r["checked_at"], "first_lp": r["lp_usd"]})
        entry["last_lp"] = r["lp_usd"]
    for entry in out.values():
        entry["age"] = format_age(now - entry["first_ts"])
        entry["lp_kept"] = format_lp_kept(entry["first_lp"], entry.get("last_lp"))
    return out


def na(v) -> str:
    """Plain 'n/a' for missing values. Never a math-mode or escaped form."""
    return "n/a" if v is None or v == "" else ascii_text(v)


def abbrev_address(addr: str | None) -> str:
    """0x8b6d64...7777 or GXjSWD...pump. The full address is kept in the database."""
    if not addr:
        return "n/a"
    if len(addr) <= 14:
        return ascii_text(addr)
    head = addr[:8] if addr.lower().startswith("0x") else addr[:6]
    return f"{head}...{addr[-4:]}"


def controls_text(privileges_json: str | None) -> str:
    """Admin control categories as readable words, e.g. 'upgradeable proxy, admin vault sweep'."""
    try:
        keys = sorted(json.loads(privileges_json or "{}").keys())
    except ValueError:
        keys = []
    if not keys:
        return "none listed"
    return ", ".join(k.replace("_", " ") for k in keys)


DRAINED_LP_PCT = 20.0


def lp_kept_cell(latest_pct: float | None) -> str:
    """LP kept from the latest shadow observation, matching Section 3."""
    if latest_pct is None:
        return "n/a"
    text = f"{latest_pct:.2f}%"
    return f"{text} (DRAINED)" if latest_pct < DRAINED_LP_PCT else text


def section2_rows(pools: list[dict], lifecycle: dict, shadow_latest: dict) -> list[list[str]]:
    """Rows for Section 2. Active pools first, drained pools (latest LP kept under 20%) last."""
    keyed = []
    for p in pools:
        key = (p["token_address"], p["chain"])
        latest = shadow_latest.get(key)
        drained = latest is not None and latest < DRAINED_LP_PCT
        row = [abbrev_address(p["token_address"]), na(p["chain"]), na(p["pool_type"]),
               _num(p["lp_usd"]), _num(p["market_cap_usd"]),
               "n/a" if p["lp_to_mcap_ratio"] is None else f"{p['lp_to_mcap_ratio']:.4f}",
               _pct(p["sell_tax_pct"]),
               "yes" if p["is_honeypot"] == 1 else ("no" if p["is_honeypot"] == 0 else "n/a"),
               "yes" if p["is_mintable"] == 1 else ("no" if p["is_mintable"] == 0 else "n/a"),
               lifecycle.get(key, {}).get("age", "n/a"),
               lp_kept_cell(latest)]
        keyed.append((drained, row))
    keyed.sort(key=lambda item: item[0])  # stable sort: active first, drained last
    return [row for _, row in keyed]


def shadow_latest_lp(conn) -> dict:
    """(token, chain) -> latest LP retention % from the shadow tracker (same source as Section 3)."""
    return {(r["token_address"], r["chain"]): r["lp_retention_pct"]
            for r in shadow.summary(conn) if r["lp_retention_pct"] is not None}


def effective_score(a) -> float:
    """Adjusted score when on-chain context exists, else the static score."""
    keys = a.keys() if hasattr(a, "keys") else []
    adj = a["adjusted_risk_score"] if "adjusted_risk_score" in keys else None
    return float(adj if adj is not None else (a["risk_score"] or 0))


def onchain_text(a) -> str:
    """Short on-chain status for Section 4, e.g. 'renounced, clone'."""
    keys = a.keys() if hasattr(a, "keys") else []
    raw = a["onchain_json"] if "onchain_json" in keys else None
    if not raw:
        return "not checked"
    try:
        ctx = json.loads(raw)
    except ValueError:
        return "n/a"
    if ctx.get("status") != "ok":
        return "lookup failed"
    parts = [ctx.get("owner_status") or "n/a"]
    if ctx.get("is_minimal_clone"):
        parts.append("clone")
    elif ctx.get("upgradeable"):
        parts.append("upgradeable")
    return ", ".join(p.replace("_", " ") for p in parts)


def score_text(a) -> str:
    raw = float(a["risk_score"] or 0)
    eff = effective_score(a)
    return f"{raw:.0f}" if abs(raw - eff) < 0.5 else f"{raw:.0f} -> {eff:.0f}"


def high_risk_warnings(qualifying_pools, audits, threshold: float = HIGH_RISK_SCORE) -> list[dict]:
    """Qualifying EVM tokens whose saved contract audit scores above `threshold`.

    GoPlus can pass a token while its Solidity source still has backdoor-style admin controls,
    so these are listed beneath the pool table rather than treated as clean.
    """
    by_key = {(a["address"].lower(), a["chain"]): a for a in audits}
    out = []
    for p in qualifying_pools:
        if p["chain"] not in EVM_CHAINS:
            continue
        a = by_key.get((p["token_address"].lower(), p["chain"]))
        if a is None or effective_score(a) <= threshold:
            continue
        try:
            controls = sorted(json.loads(a["admin_privileges_json"] or "{}").keys())
        except ValueError:
            controls = []
        out.append({"token": p["token_address"], "chain": p["chain"],
                    "name": a["name"] or "unnamed", "score": effective_score(a),
                    "controls": ", ".join(controls) or "none listed"})
    return out


def warning_text(w: dict) -> str:
    return (f"WARNING: {w['name']} ({w['chain']} {w['token']}) has an audit score of "
            f"{w['score']:.0f} (above {HIGH_RISK_SCORE}, after on-chain checks) with admin "
            f"controls: {w['controls']}. "
            "Passing GoPlus checks does not clear this. Treat as high risk until reviewed.")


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
    order = {"liquidity_removed": 0, "honeypot": 0, "severe_drop": 1, "price_collapse": 2}
    out.sort(key=lambda a: order.get(a.get("outcome"), 3))
    return out


def snapshot_stats(conn) -> dict:
    pools = _latest_pools(conn)
    qualifying = [p for p in pools if ls.reject_code(dict(p)) is None]
    audits = _latest_audits(conn)
    return {
        "pools_total": len(pools),
        "pools_qualifying": len(qualifying),
        "audits": len(audits),
        "high_risk_audits": sum(1 for a in audits if effective_score(a) > HIGH_RISK_SCORE),
        "shadow": shadow.summary_metrics(conn),
        "alerts": shadow_alerts(conn),
        "active_pools": sum(1 for v in shadow_latest_lp(conn).values() if v >= DRAINED_LP_PCT),
        "drained_pools": sum(1 for v in shadow_latest_lp(conn).values() if v < DRAINED_LP_PCT),
        "drained_qualifying": sum(
            1 for p in qualifying
            if (shadow_latest_lp(conn).get((p["token_address"], p["chain"])) or 100) < DRAINED_LP_PCT),
    }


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
    if not {"listed_at", "item_json"} <= {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}:
        # an older radar database: apply the schema change once, with a writable connection
        conn.close()
        from opportunity_radar import db as _odb
        _odb.connect(path).close()
        conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        conn.row_factory = sqlite3.Row
    try:
        listed_cutoff = now - PROTOCOL_MAX_AGE_DAYS * 86400
        rows = conn.execute(
            "SELECT source, external_id, title, url, score, published_at, listed_at, item_json,"
            " reasons_json FROM opportunities"
            " WHERE last_seen >= ? AND score > 0 AND item_json IS NOT NULL"
            "   AND NOT (source = 'defillama_protocols'"
            "            AND COALESCE(listed_at, first_seen) < ?)"
            " ORDER BY score DESC, published_at DESC",
            (since, listed_cutoff)).fetchall()
    finally:
        conn.close()
    items = []
    for r in rows:
        item = dict(r)
        if not item.get("url") and item["source"] == "defillama_protocols":
            item["url"] = f"https://defillama.com/protocol/{item['external_id']}"
        if item.get("item_json"):
            # rescore with the current rules, so stored scores never go stale
            from opportunity_radar import scorer as _sc
            data = json.loads(item["item_json"])
            if item["source"] == "defillama_protocols" and not (
                    data.get("listed_at") and data["listed_at"] >= listed_cutoff):
                # DefiLlama gave no listing date (long-established protocols) or an old one.
                # The first time we saw it is not a launch date, so it is not shown as new.
                continue
            score, _, flags = _sc.score_item(data, now)
            if "spam" in flags:
                continue
            item["score"] = score
            item["published_at"] = data.get("published_at")
            item["listed_at"] = data.get("listed_at") or item.get("listed_at")
        if item["score"] <= 0:
            continue
        items.append(item)
    items.sort(key=lambda i: (-i["score"], -(i["published_at"] or 0)))
    return items[:RADAR_TOP_N]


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

    def need_space(self, height: float) -> None:
        """Start a new page when the next block would cross the bottom margin."""
        if self.get_y() + height > self.page_break_trigger:
            self.add_page()

    def section(self, title: str, min_space: float = 30):
        self.need_space(min_space)  # keep a heading with its first rows
        self.ln(3)
        self.set_font("Helvetica", "B", 13)
        self.cell(0, 8, ascii_text(title, 100), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 9)

    def note(self, text: str):
        self.set_font("Helvetica", "I", 8)
        self.multi_cell(0, 4, ascii_text(text, 600), new_x="LMARGIN", new_y="NEXT")
        self.set_font("Helvetica", "", 9)

    def fit(self, text: str, width: float) -> str:
        """Shorten text with '...' until it fits the cell (fpdf does not clip overflow)."""
        text = str(text)
        if self.get_string_width(text) <= width - 2:
            return text
        while text and self.get_string_width(text + "...") > width - 2:
            text = text[:-1]
        return text + "..."

    def _header_row(self, headers, widths):
        self.set_font("Helvetica", "B", 8)
        self.set_fill_color(230, 230, 230)
        for h, w in zip(headers, widths):
            self.cell(w, 6, self.fit(ascii_text(h, 60), w), border=1, fill=True)
        self.ln()
        self.set_font("Helvetica", "", 7.5)

    def table(self, headers: list[str], widths: list[float], rows: list[list[str]]):
        """Single-line rows. The header is reprinted on each new page and rows never split."""
        row_h = 5.5
        self.need_space(6 + row_h * 2)
        self._header_row(headers, widths)
        if not rows:
            self.cell(sum(widths), row_h, "none", border=1, new_x="LMARGIN", new_y="NEXT")
            return
        for row in rows:
            if self.get_y() + row_h > self.page_break_trigger:
                self.add_page()
                self._header_row(headers, widths)
            for val, w in zip(row, widths):
                self.cell(w, row_h, self.fit(ascii_text(val, 200), w), border=1)
            self.ln()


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
    pdf.cell(0, 6, ascii_text(f"Generated {ts}. Triage output, not investment advice."),
             new_x="LMARGIN", new_y="NEXT")

    # 1. Executive summary
    pdf.section("1. Executive summary")
    summary = [
        ["Pools in database", str(stats["pools_total"])],
        ["Qualifying pools (LP >= 15k USD, LP/MCap >= 0.05, GoPlus data present)",
         str(stats["pools_qualifying"])],
        ["  of which LP has since fallen below 20% (moved to Section 3)",
         str(stats["drained_qualifying"])],
        ["Contract audits", str(stats["audits"])],
        ["High-risk contract audits (score > 50 after on-chain checks)",
         str(stats["high_risk_audits"])],
        ["Tracked pools (shadow)", str(sh["tracked_pools"])],
        ["Active pools (LP >= 50%)", _pct(sh["active_pct"])],
        ["Liquidity removed or honeypot (LP < 20%, beyond the price fall)",
         _pct(sh.get("liquidity_removed_pct"))],
        ["Price collapse (LP < 20%, in line with the price fall: holders sold)",
         _pct(sh.get("price_collapse_pct"))],
        ["Median / mean price return since entry",
         f"{_pct(sh['median_return_pct'])} / {_pct(sh['mean_return_pct'])}"],
        ["Pools with honeypot or tax flips", str(sh["flip_pools"])],
        ["Active alerts", str(len(stats["alerts"]))],
    ]
    pdf.table(["Metric", "Value"], [120, 60], summary)

    # 2. Qualifying pools
    pdf.section("2. Qualifying pools")
    qual = [dict(p) for p in _latest_pools(conn) if ls.reject_code(dict(p)) is None]
    solana_unknown = sum(1 for p in qual if p["chain"] == "sol"
                         and (p["sell_tax_pct"] is None or p["is_honeypot"] is None))
    life = pool_lifecycle(conn, generated_at)
    latest_lp = shadow_latest_lp(conn)
    dropped = [p for p in qual
               if (latest_lp.get((p["token_address"], p["chain"])) or 100) < DRAINED_LP_PCT]
    qual = [p for p in qual if p not in dropped]
    rows = section2_rows(qual, life, latest_lp)
    pdf.table(["Token", "Chain", "DEX", "LP USD", "Mkt cap USD", "LP/MCap", "Sell tax",
               "Honeypot", "Mintable", "Age", "LP kept"],
              [44, 12, 22, 26, 28, 20, 18, 20, 20, 18, 34], rows[:60])
    for w in high_risk_warnings(qual, _latest_audits(conn)):
        pdf.note(warning_text(w))
    if dropped:
        pdf.note(f"{len(dropped)} pool(s) that qualified at discovery now keep under "
                 f"{DRAINED_LP_PCT:.0f}% of their LP and are listed in Section 3 instead.")
    if solana_unknown:
        pdf.note(f"Note: {solana_unknown} Solana token(s) show n/a for sell tax and honeypot. "
                 "GoPlus does not report these checks for Solana tokens, so they are unknown, "
                 "not passed.")

    # 3. Shadow tracker performance and alerts
    pdf.section("3. Shadow tracker performance and alerts")
    alert_rows = []
    for a in stats["alerts"][:40]:
        why = []
        if a["rugged"]:
            why.append({"liquidity_removed": "liquidity removed",
                        "honeypot": "honeypot flip",
                        "price_collapse": "price collapse (holders sold)",
                        "severe_drop": "LP drop, cause unknown"}.get(a.get("outcome"), "LP drop"))
        if a["tax_changed"] == 1:
            why.append("tax change")
        alert_rows.append([a["token_address"], a["chain"], _pct(a["price_change_pct"]),
                           _pct(a["lp_retention_pct"]), ", ".join(why)])
    pdf.table(["Token", "Chain", "Price chg", "LP kept", "Alert reason"],
              [80, 16, 30, 30, 90], alert_rows)
    pdf.note("Price change is measured from each pool's first snapshot. 'Liquidity removed' "
             "means LP value fell well below what the price fall alone explains (constant-product "
             "estimate: LP value moves with the square root of price). 'Price collapse' means LP "
             "fell in line with the price, so holders sold but liquidity was not pulled. Treat "
             "these figures as monitoring, not evidence of edge.")

    # 4. Contract audit findings
    pdf.section("4. Contract audit findings")
    crow = []
    for a in sorted(_latest_audits(conn), key=effective_score, reverse=True):
        verified = "yes" if a["is_verified"] else ("no" if a["is_verified"] == 0 else "n/a")
        crow.append([na(a["name"] or "unnamed"), abbrev_address(a["address"]), na(a["chain"]),
                     verified, na(a["yield_mechanism"]), score_text(a), onchain_text(a),
                     controls_text(a["admin_privileges_json"])])
    pdf.table(["Name", "Address", "Chain", "Verified", "Yield mechanism", "Score", "On-chain",
               "Admin controls"],
              [30, 34, 12, 14, 48, 18, 34, 88], crow[:60])
    pdf.note("Score shows the static score, then '->' the score after on-chain checks where "
             "they change it: a minimal clone cannot be upgraded, and controls that only a "
             "renounced owner could use cannot be used.")

    # 5. Top Global Opportunities ($0-$50 Radar)
    pdf.section("5. Top Global Opportunities ($0-$50 Radar)")
    radar = radar_items(radar_db, generated_at)
    if radar is None:
        pdf.note("Radar not run yet: data/opportunity_radar.db not found. Run "
                 "python -m opportunity_radar.cli scan to include this section.")
    else:
        pdf.note(f"Items seen in the last {RADAR_WINDOW_DAYS} days, highest score first. Scores "
                 "are rule-based triage (freshness, low entry capital, verifiable funding or "
                 "liquidity). Spam-filtered items score 0. Not investment advice.")
        rrows = [[f"{r['score']:.0f}", r["source"],
                  _date(r["listed_at"] if r["source"] == "defillama_protocols" and r.get("listed_at")
                        else r["published_at"]),
                  r["title"], r["url"] or "n/a"] for r in radar]
        pdf.table(["Score", "Source", "Date", "Title", "URL"], [14, 40, 22, 106, 90], rrows)
    return bytes(pdf.output())


def build_pdf(conn, out_path: Path | str, radar_db: Path | str | None = None) -> Path:
    data = build_pdf_bytes(conn, radar_db=radar_db)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)
    return out
