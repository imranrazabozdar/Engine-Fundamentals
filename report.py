"""
"Was it up to expectations?" — the hardest part, and the part most likely to be
faked by a system that doesn't think about it carefully.

THE HONEST PROBLEM
------------------
"Beat/missed consensus" requires consensus. Pakistan has no free, machine-readable
sell-side estimate feed. Real consensus lives in AKD, Topline, Arif Habib, JS and
Insight Securities notes, and on Bloomberg/Refinitiv terminals. All paid, most
not licensable for redistribution.

So a free system CANNOT truthfully say "beat consensus by 4%". Anything that
claims to is inventing the estimate. What it CAN do is state a baseline
explicitly and measure against that. Below are four honest baselines, in
descending order of quality:

  1. BROKER   — real analyst estimates, if you have entered or licensed them.
                Only this one supports the phrase "versus consensus".
  2. TREND    — extrapolation of the last 4-8 reported periods (regression on
                revenue, margin held at trailing average). Good for stable names,
                useless for cyclicals.
  3. SEASONAL — same period last year adjusted by the trailing four-quarter
                growth rate. Handles seasonality; naive on inflection.
  4. NAIVE    — same period last year, unadjusted. Weakest, always available.

The report ALWAYS names which baseline was used. Never let the output imply
consensus when the baseline was trend extrapolation — that is the difference
between analysis and fabrication.
"""

from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

from anthropic import Anthropic

from .ingest import db
from .schema import Financials
from .ratios import Ratios, compute, flags
from .forensics import run_all, summary_lines
from .context import build_context, narrative_lines, store_period, peers_for

client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
MODEL = "claude-sonnet-5"

HISTORY_SCHEMA = """
CREATE TABLE IF NOT EXISTS history (
    ticker TEXT, period_end TEXT, months INTEGER,
    revenue REAL, gross_profit REAL, net_income REAL, eps REAL,
    PRIMARY KEY (ticker, period_end, months)
);
CREATE TABLE IF NOT EXISTS estimates (
    ticker TEXT, period_end TEXT, source TEXT,
    revenue REAL, net_income REAL, eps REAL, note TEXT,
    PRIMARY KEY (ticker, period_end, source)
);
"""


@dataclass
class Expectation:
    basis: str                       # broker | trend | seasonal | naive
    quality: str                     # high | medium | low
    revenue: Optional[float] = None
    net_income: Optional[float] = None
    eps: Optional[float] = None
    n_periods: int = 0
    caveat: str = ""


def build_expectation(f: Financials) -> Expectation:
    con = db()
    con.executescript(HISTORY_SCHEMA)

    # 1. Broker estimates, if any were entered
    est = con.execute(
        "SELECT source, revenue, net_income, eps FROM estimates "
        "WHERE ticker = ? AND period_end = ?", (f.ticker, f.period_end)
    ).fetchall()
    if est:
        n = len(est)
        con.close()
        return Expectation(
            basis="broker", quality="high",
            revenue=sum(e[1] for e in est if e[1]) / n,
            net_income=sum(e[2] for e in est if e[2]) / n,
            eps=sum(e[3] for e in est if e[3]) / n,
            n_periods=n,
            caveat=f"Mean of {n} broker estimate(s): "
                   f"{', '.join(e[0] for e in est)}.",
        )

    # 2/3. History-based
    hist = con.execute(
        "SELECT period_end, revenue, gross_profit, net_income FROM history "
        "WHERE ticker = ? AND months = ? AND period_end < ? "
        "ORDER BY period_end DESC LIMIT 8",
        (f.ticker, f.months_in_period, f.period_end)
    ).fetchall()
    con.close()

    if len(hist) >= 4:
        revs = [h[1] for h in hist if h[1]]
        nis = [h[3] for h in hist if h[3]]
        # Trailing average YoY growth across available comparable periods
        gr = [(revs[i] - revs[i + 1]) / revs[i + 1]
              for i in range(len(revs) - 1) if revs[i + 1]]
        g = sum(gr) / len(gr) if gr else 0.0
        margin = (sum(nis) / sum(revs)) if revs and sum(revs) else 0.0
        proj_rev = revs[0] * (1 + g)
        return Expectation(
            basis="trend", quality="medium",
            revenue=proj_rev, net_income=proj_rev * margin,
            n_periods=len(hist),
            caveat=f"Extrapolated from {len(hist)} prior comparable periods "
                   f"(avg growth {g:.1%}, avg net margin {margin:.1%}). "
                   "NOT broker consensus.",
        )

    # 4. Naive
    return Expectation(
        basis="naive", quality="low",
        revenue=f.prior_revenue or None,
        net_income=f.prior_net_income or None,
        n_periods=1,
        caveat="Baseline is simply the prior-year comparative period. This is the "
               "weakest possible benchmark and is NOT consensus. Any 'beat' or "
               "'miss' language below means only 'versus last year'.",
    )


def surprise(actual: Optional[float], exp: Optional[float]) -> Optional[float]:
    if actual is None or exp is None or exp == 0:
        return None
    return (actual - exp) / abs(exp)


# ------------------------------------------------------------------- report

REPORT_SYS = """You are writing an equity research note on a Pakistan Stock \
Exchange company that has just reported results.

You will be given: (a) extracted line items, (b) a COMPLETE table of ratios that \
have ALREADY BEEN CALCULATED in verified code, (c) deterministic red flags, \
(d) forensic model scores, (e) historical and peer CONTEXT, and (f) an \
expectations baseline with a stated quality level.

ABSOLUTE RULES:

1. DO NOT PERFORM ARITHMETIC. Every number you need has been computed for you. \
Quote the supplied figures exactly. If a number you want is not in the supplied \
data, say it is unavailable — do not derive it. Any arithmetic you attempt will \
be wrong and will be caught.

2. THE EXPECTATIONS BASELINE IS NOT NECESSARILY CONSENSUS. Check the `basis` \
field. Only if basis == "broker" may you use the words "consensus", "beat", or \
"missed". For "trend", "seasonal" or "naive", you must say "versus our \
extrapolated baseline" or "versus last year" and explicitly state that no broker \
consensus was available. Misrepresenting this is the worst error you can make.

3. LEAD WITH CONTEXT, NOT LEVELS. A raw ratio is nearly meaningless alone. "DIO \
of 176 days" is trivia; "DIO of 176 days, outside its entire recorded range and 42 \
days above the peer median" is a finding. Where context is supplied, every \
significant number you cite must carry its historical percentile or peer \
comparison. Where context is absent, say the metric lacks a baseline rather than \
implying one.

3b. DISTINGUISH COMPANY-SPECIFIC FROM SECTOR-WIDE. If a metric is poor versus the \
company's own history BUT in line with peers, that is an industry condition and \
you must say so — treating a sector-wide move as a company failing is a serious \
analytical error. The reverse (poor versus peers, normal versus own history) means \
a persistent laggard.

3c. FORENSIC SCORES ARE SCREENS, NOT VERDICTS. A flagged Beneish M-score means the \
accounting profile resembles manipulators in Beneish's sample; it is NOT evidence \
of fraud and false positives are common. Always report a score's `reliability`. If \
a score is "suppressed", say it could not be computed and name the missing inputs \
— never present a suppressed score as though it were clean.

3d. STILL LEAD WITH THE TENSION. Good analysis finds where the story disagrees \
with itself — profitable but cash-consuming, growing but margin-compressing, cheap \
but levered. State that tension in the first two lines.

4. CASH BEFORE EARNINGS. Where OCF/NI is weak or negative, that is the headline, \
regardless of what reported profit did. Accounting profit that does not convert \
to cash is the single most reliable warning sign in this market.

5. NAME THE MECHANISM. Not "margins fell" but "gross margin compressed 1.34ppt \
while marketing spend held at 23.7% of sales". Not "liquidity worsened" but \
"working capital swung Rs1.62bn negative as short-term borrowings reached \
Rs5.55bn".

6. SEPARATE horizons: what this print means for the next quarter, the next year, \
and the long-term investment case. They frequently disagree.

7. STATE WHAT WOULD CHANGE YOUR MIND. Name the specific line item to watch in the \
next filing.

8. NO RECOMMENDATION. Do not issue buy/sell/hold. Describe the financial position \
and its risks; the reader decides.

Write in tight, scannable sections. Every claim must trace to a supplied number."""


def build_report(f: Financials, r: Ratios, exp: Expectation,
                 forensic: Optional[dict] = None,
                 context_lines: Optional[list] = None,
                 sector: str = "") -> str:
    rd = {k: v for k, v in r.to_dict().items() if v is not None}
    surprises = {
        "revenue_vs_baseline": surprise(f.revenue, exp.revenue),
        "net_income_vs_baseline": surprise(f.net_income, exp.net_income),
    }

    prompt = f"""COMPANY: {f.company or f.ticker} ({f.ticker})
PERIOD: {f.period_label} ended {f.period_end} | {f.months_in_period}-month cumulative
BASIS: {f.basis} | audited: {f.audited}
PRICE: Rs{f.price}

EXTRACTED LINE ITEMS (PKR mn)
{json.dumps(f.to_dict(), indent=2, default=str)}

CALCULATED RATIOS — these are verified, use them verbatim, do not recompute
{json.dumps(rd, indent=2)}

DETERMINISTIC RED FLAGS
{json.dumps(flags(f, r), indent=2)}

FORENSIC MODEL SCORES (respect each `reliability`; suppressed != clean)
{json.dumps(forensic or {}, indent=2, default=str)}

HISTORICAL & PEER CONTEXT (sector: {sector or "unclassified"})
{json.dumps(context_lines or ["No context available — no stored history or peers yet."], indent=2)}

EXPECTATIONS BASELINE
basis: {exp.basis}   quality: {exp.quality}
expected revenue: {exp.revenue}
expected net income: {exp.net_income}
caveat: {exp.caveat}

SURPRISE VS THAT BASELINE (fraction, not percent)
{json.dumps(surprises, indent=2)}

EXTRACTION NOTES (flag any that undermine confidence)
{json.dumps(f.extraction_notes, indent=2)}

Write the note."""

    msg = client.messages.create(
        model=MODEL, max_tokens=3000, system=REPORT_SYS,
        messages=[{"role": "user", "content": prompt}],
    )
    return "".join(b.text for b in msg.content if b.type == "text")


def analyse_filing(f: Financials, store: bool = True) -> dict:
    r = compute(f)
    exp = build_expectation(f)

    sector, _ = peers_for(f.ticker)
    forensic = run_all(f, sector=sector)
    ctx = build_context(f, r, sector)
    ctx_lines = narrative_lines(ctx)

    note = build_report(f, r, exp, forensic, ctx_lines, sector)

    # Persist AFTER analysis so the current period never contaminates its own
    # historical baseline.
    if store:
        store_period(f, sector, r)

    return {
        "ticker": f.ticker,
        "sector": sector,
        "period": f.period_label,
        "ratios": r.to_dict(),
        "flags": flags(f, r),
        "forensics": forensic,
        "context": ctx,
        "expectation_basis": exp.basis,
        "expectation_quality": exp.quality,
        "expectation_caveat": exp.caveat,
        "note": note,
        "generated": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else None
    if not path:
        print("usage: python -m psxwatch.report <extracted/TICKER_xxx.json>")
        raise SystemExit(1)
    data = json.loads(open(path).read())
    notes = data.pop("extraction_notes", [])
    f = Financials(**data)
    f.extraction_notes = notes
    res = analyse_filing(f)
    print(res["note"])
    print("\n--- baseline:", res["expectation_basis"],
          f"({res['expectation_quality']}) —", res["expectation_caveat"])
