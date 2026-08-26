"""
Context engine: history and peers.

This is the module that converts a number into a finding.

"AGP's DIO is 176 days" is trivia. "AGP's DIO is 176 days, the highest of its
last 8 halves and 41 days above its own 3-year median, while the pharma peer
median this period is 152" is analysis. Same arithmetic, completely different
information content.

Two independent comparisons, and they answer different questions:

  TIME SERIES (vs the company's own history)  -> "is this a break in trend?"
  CROSS SECTION (vs sector peers, same period) -> "is this company-specific or
                                                  is the whole industry doing it?"

You need both. A ratio that is bad versus history but matches every peer is a
sector story, not a company story — and treating it as company-specific is one
of the most common analytical errors there is.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from dataclasses import dataclass, asdict, field
from typing import Optional

from .ingest import db
from .ratios import Ratios, compute
from .schema import Financials

CONTEXT_SCHEMA = """
CREATE TABLE IF NOT EXISTS ratio_history (
    ticker     TEXT,
    period_end TEXT,
    months     INTEGER,
    sector     TEXT,
    ratios_json TEXT,
    PRIMARY KEY (ticker, period_end, months)
);
CREATE INDEX IF NOT EXISTS idx_rh_sector ON ratio_history(sector, period_end);
"""

# Ratios where a HIGHER value is worse. Used to phrase percentiles in terms of
# "better/worse" rather than "higher/lower", which is what a reader actually
# wants and is easy to get backwards.
HIGHER_IS_WORSE = {
    "dio", "dso", "ccc", "cogs_pct", "admin_pct", "selling_pct",
    "other_exp_pct", "finance_cost_pct", "effective_tax_rate",
    "debt_to_assets", "debt_to_equity", "liabilities_to_assets",
    "net_debt_to_ebit_annualised", "accrual_ratio", "dividend_payout",
    "pb", "ptbv", "pe_annualised", "ev_to_ebit_annualised",
}
# dpo is deliberately excluded — longer supplier credit is usually favourable,
# but extreme values can signal payment distress. Ambiguous by nature; the
# report prompt is told to treat it as directionally neutral.

TRACKED = [
    "revenue_growth", "gross_margin", "ebit_margin", "net_margin",
    "roe", "roa", "dio", "dso", "dpo", "ccc", "current_ratio", "quick_ratio",
    "debt_to_equity", "interest_coverage", "ocf_to_ni", "accrual_ratio",
    "pb", "pe_annualised",
]


@dataclass
class MetricContext:
    metric: str
    current: Optional[float] = None
    hist_median: Optional[float] = None
    hist_min: Optional[float] = None
    hist_max: Optional[float] = None
    hist_n: int = 0
    percentile: Optional[float] = None      # position within own history
    is_extreme: bool = False                # best or worst in available history
    direction: str = ""                     # better | worse | in line
    peer_median: Optional[float] = None
    peer_n: int = 0
    vs_peer: str = ""                       # better | worse | in line
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def store_period(f: Financials, sector: str, r: Optional[Ratios] = None) -> None:
    """Persist a computed period so future filings have something to compare to."""
    r = r or compute(f)
    con = db()
    con.executescript(CONTEXT_SCHEMA)
    con.execute(
        "INSERT OR REPLACE INTO ratio_history "
        "(ticker, period_end, months, sector, ratios_json) VALUES (?,?,?,?,?)",
        (f.ticker, f.period_end, f.months_in_period, sector,
         json.dumps(r.to_dict())))
    con.commit()
    con.close()


def _percentile(value: float, series: list[float]) -> float:
    """Fraction of historical observations at or below `value`."""
    if not series:
        return 0.0
    return sum(1 for s in series if s <= value) / len(series)


def build_context(f: Financials, r: Ratios, sector: str,
                  metrics: Optional[list[str]] = None) -> dict[str, dict]:
    metrics = metrics or TRACKED
    con = db()
    con.executescript(CONTEXT_SCHEMA)

    # --- own history: same company, same period length, earlier dates
    hist_rows = con.execute(
        "SELECT ratios_json FROM ratio_history WHERE ticker = ? AND months = ? "
        "AND period_end < ? ORDER BY period_end DESC LIMIT 12",
        (f.ticker, f.months_in_period, f.period_end)).fetchall()
    hist = [json.loads(h[0]) for h in hist_rows]

    # --- peers: same sector, same period end, same period length, other tickers
    peer_rows = con.execute(
        "SELECT ticker, ratios_json FROM ratio_history WHERE sector = ? "
        "AND period_end = ? AND months = ? AND ticker != ?",
        (sector, f.period_end, f.months_in_period, f.ticker)).fetchall()
    peers = [json.loads(p[1]) for p in peer_rows]
    con.close()

    cur = r.to_dict()
    out: dict[str, dict] = {}

    for m in metrics:
        val = cur.get(m)
        if val is None:
            continue
        mc = MetricContext(metric=m, current=val)

        series = [h[m] for h in hist if h.get(m) is not None]
        if series:
            mc.hist_n = len(series)
            mc.hist_median = statistics.median(series)
            mc.hist_min, mc.hist_max = min(series), max(series)
            mc.percentile = _percentile(val, series)
            # Require a strict outlier AND enough history to mean anything.
            # A value that merely ties the previous max is not "extreme", and
            # with fewer than 4 observations nothing is.
            mc.is_extreme = (mc.hist_n >= 4
                             and (val > mc.hist_max or val < mc.hist_min))

            worse_high = m in HIGHER_IS_WORSE
            if mc.hist_median and abs(val - mc.hist_median) / abs(mc.hist_median) > 0.10:
                higher = val > mc.hist_median
                mc.direction = ("worse" if higher == worse_high else "better")
            else:
                mc.direction = "in line"

            if mc.hist_n < 4:
                mc.note = (f"Only {mc.hist_n} prior period(s) available — "
                           "treat trend language cautiously.")
        else:
            mc.note = "No history stored for this metric yet."

        pseries = [p[m] for p in peers if p.get(m) is not None]
        if pseries:
            mc.peer_n = len(pseries)
            mc.peer_median = statistics.median(pseries)
            if mc.peer_median and abs(val - mc.peer_median) / abs(mc.peer_median) > 0.10:
                higher = val > mc.peer_median
                mc.vs_peer = "worse" if higher == (m in HIGHER_IS_WORSE) else "better"
            else:
                mc.vs_peer = "in line"

        out[m] = mc.to_dict()
    return out


def narrative_lines(ctx: dict[str, dict], limit: int = 8) -> list[str]:
    """
    Human-readable context, most notable first. Fed to the report prompt so the
    model describes deviations rather than re-listing raw ratios.
    """
    scored = []
    for m, c in ctx.items():
        weight = 0.0
        if c.get("is_extreme"):
            weight += 2.0
        if c.get("direction") in ("better", "worse"):
            weight += 1.0
        if c.get("vs_peer") in ("better", "worse"):
            weight += 1.0
        if c.get("percentile") is not None:
            weight += abs(c["percentile"] - 0.5)
        scored.append((weight, m, c))

    scored.sort(reverse=True, key=lambda x: x[0])
    lines = []
    for _, m, c in scored[:limit]:
        parts = [f"{m} = {c['current']:.4g}"]
        if c.get("hist_n"):
            phrase = ("in line with its own history" if c["direction"] == "in line"
                      else f"{c['direction']} than typical for this company")
            parts.append(
                f"own history n={c['hist_n']}, median {c['hist_median']:.4g}, "
                f"percentile {c['percentile']:.0%}"
                + (" — EXTREME, outside its entire recorded range"
                   if c["is_extreme"] else "")
                + f", {phrase}")
        if c.get("peer_n"):
            pphrase = ("in line with peers" if c["vs_peer"] == "in line"
                       else f"{c['vs_peer']} than peers")
            parts.append(f"peer median {c['peer_median']:.4g} "
                         f"(n={c['peer_n']}), {pphrase}")
        if c.get("note"):
            parts.append(c["note"])
        lines.append(" | ".join(parts))
    return lines


# --------------------------------------------------------------- peer sets

PEER_SETS = {
    "Pharmaceuticals": ["AGP", "SEARL", "HINOON", "FEROZ", "CPHL", "GLAXO",
                        "ABOT", "MACTER", "SAPL"],
    "Refining":        ["ATRL", "NRL", "PRL", "CNERGY"],
    "OMC":             ["PSO", "APL", "WAFI", "HTL", "SHEL"],
    "E&P":             ["OGDC", "PPL", "POL", "MARI"],
    "Fertiliser":      ["EFERT", "FFC", "FATIMA", "AGL"],
    "Cement":          ["LUCK", "DGKC", "MLCF", "FCCL", "CHCC", "KOHC", "PIOC"],
    "Banks":           ["HBL", "UBL", "MCB", "BAFL", "MEBL", "BAHL", "NBP"],
    "Textile":         ["NML", "GATM", "ILP", "KTML", "NCL"],
    "Autos":           ["INDU", "HCAR", "PSMC", "MTL", "GHNI"],
    "Power":           ["HUBC", "KAPCO", "NPL", "NCPL"],
    "Tech":            ["SYS", "AVN", "NETSOL", "TRG"],
    "Food":            ["NESTLE", "UPFL", "NATF", "FCEPL"],
}

SECTOR_OF = {t: s for s, ts in PEER_SETS.items() for t in ts}


def peers_for(ticker: str) -> tuple[str, list[str]]:
    sector = SECTOR_OF.get(ticker, "")
    return sector, [t for t in PEER_SETS.get(sector, []) if t != ticker]
