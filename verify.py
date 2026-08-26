"""
Exposure verification from primary documents.

THE QUESTION THIS ANSWERS
-------------------------
"Can't the LLMs just talk to each other and work out the exposures?"

Partly. The distinction that matters:

  AUTOMATABLE   Reading a segment revenue table out of an annual report PDF into
                structured numbers. This is transcription. Models are good at it,
                and it is most of the manual labour.

  NOT AUTOMATABLE BY DEBATE
                Establishing what MLCF's North/South revenue split actually IS.
                Two models discussing that question without the document in front
                of them will agree — and their agreement is not evidence. They
                share training data, so they share priors, so consensus is
                correlated error wearing the costume of verification. That is
                worse than no check, because it manufactures false confidence.

The rule this module enforces: AGENTS GET SOURCES, NOT OPINIONS.

  Extractor  reads the PDF, emits segment tables WITH page numbers and quotes
  Challenger re-reads THE SAME PDF and attacks the extraction — grounded
             disagreement about a document, not speculation about the world
  Code       computes the actual exposure shares from the extracted tables
  Reconciler compares the derived exposure against the standing prior and
             flags divergence for human review

Note where the arithmetic lives: the models extract the segment revenue LINES.
`derive_exposures()` computes the shares. Same rule as ratios.py — if a model
divides 12,400 by 31,000 to get a revenue share, nobody can check it.

WHAT MULTI-AGENT DEBATE IS ACTUALLY GOOD FOR
--------------------------------------------
Not fact-finding. It is genuinely useful for INTERPRETATION once the facts are
fixed: bull vs bear on an agreed number set, where the disagreement itself is the
output. `debate_interpretation()` at the bottom does that, and it is deliberately
forbidden from introducing any new figure.
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from anthropic import Anthropic

from .drivers import BY_ID
from .exposure import Exposure, exposures_for
from .ingest import db

client = Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
MODEL = "claude-sonnet-5"

VERIFY_SCHEMA = """
CREATE TABLE IF NOT EXISTS exposure_evidence (
    ticker      TEXT,
    driver_id   TEXT,
    kind        TEXT,
    derived_value REAL,
    prior_value REAL,
    divergence  REAL,
    status      TEXT,      -- confirmed | revised | disputed | unverifiable
    document    TEXT,
    page        TEXT,
    quote       TEXT,
    challenge   TEXT,
    reviewed_by TEXT,
    created_at  TEXT,
    PRIMARY KEY (ticker, driver_id, kind, document)
);
"""


# --------------------------------------------------------------- extraction

EXTRACT_SYS = """You extract SEGMENT and COST STRUCTURE tables from Pakistani \
annual reports. You are a transcriber with a citation requirement.

WHAT TO FIND:
1. Segment reporting note (usually "Operating Segments" or "Segment \
Information") — revenue and where possible operating result by segment, \
geography, or product line.
2. Cost of sales note — the breakdown into raw material, fuel and power, \
packing material, salaries, depreciation, etc.
3. Any geographic or regional revenue disaggregation.
4. Export vs local revenue split.

ABSOLUTE RULES:

1. EVERY NUMBER NEEDS A CITATION. Each line must carry the page number and a \
quote under 15 words from the document. A number you cannot cite must not be \
emitted.

2. DO NOT COMPUTE SHARES OR PERCENTAGES. Emit the ABSOLUTE amounts as printed. \
Percentages are calculated downstream in verified code. If the report itself \
prints a percentage, put it in `reported_pct` but still give the absolute figure.

3. DO NOT INFER. If the report does not disaggregate revenue by region, say so \
in `not_disclosed`. Many Pakistani cement companies disclose only local versus \
export, NOT North versus South — in that case report exactly that and do not \
estimate the split from plant locations.

4. UNITS. State the units as printed and convert all figures to PKR MILLIONS. \
Record the conversion in `units_note`.

5. PERIOD. State which financial year the figures cover.

Output ONLY JSON. No prose, no fences."""


CHALLENGE_SYS = """You are auditing a colleague's extraction from an annual \
report. You have the SAME document. Your job is to find errors, not to agree.

You are rewarded for catching problems. An audit that finds nothing is usually an \
audit that did not look.

Check specifically:
- Does each cited page actually contain the claimed figure?
- Was a CONSOLIDATED figure taken where UNCONSOLIDATED was appropriate, or mixed?
- Was a prior-year column read as current year?
- Is the units conversion right? (PKR '000 vs millions is the classic error)
- Was a share INFERRED where the report does not actually disaggregate? This is \
the most important check. If the report only splits local/export and the \
extraction claims a North/South split, that is fabrication.
- Do the segment revenues sum to total revenue? If not, is there an \
unallocated/elimination line that explains the gap?
- Is a cost line double-counted across categories?

For each item, mark: confirmed | wrong | unsupported. Give the reason.

You may NOT introduce figures that are not in the document.

Output ONLY JSON."""


def _pdf_call(system: str, pdf_b64: str, text: str, max_tokens: int = 4000) -> dict:
    msg = client.messages.create(
        model=MODEL, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": [
            {"type": "document", "source": {"type": "base64",
             "media_type": "application/pdf", "data": pdf_b64}},
            {"type": "text", "text": text}]}])
    raw = "".join(b.text for b in msg.content if b.type == "text")
    raw = raw.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"error": "unparseable", "raw": raw[:1500]}


def extract_segments(pdf_path: str, ticker: str) -> dict:
    b64 = base64.b64encode(Path(pdf_path).read_bytes()).decode()
    return _pdf_call(EXTRACT_SYS, b64, f"""Extract segment and cost structure data \
for {ticker} from this annual report.

Return JSON:
{{
  "ticker": "{ticker}",
  "financial_year": "FY2025",
  "basis": "unconsolidated|consolidated",
  "units_note": "report is in PKR '000; divided by 1000 for PKR mn",
  "total_revenue": 0,
  "segments": [
    {{"name": "Local sales", "dimension": "geography|product|business",
      "revenue": 0, "operating_result": null,
      "reported_pct": null, "page": "47",
      "quote": "under 15 words from the report"}}
  ],
  "cost_of_sales": [
    {{"line": "Raw material consumed", "amount": 0, "page": "52",
      "quote": "under 15 words"}}
  ],
  "total_cost_of_sales": 0,
  "not_disclosed": ["regional split of local sales is not disaggregated"]
}}

If the report does not disaggregate something, list it in not_disclosed rather \
than estimating it.""")


def challenge_extraction(pdf_path: str, extraction: dict) -> dict:
    b64 = base64.b64encode(Path(pdf_path).read_bytes()).decode()
    return _pdf_call(CHALLENGE_SYS, b64, f"""Audit this extraction against the \
document.

EXTRACTION UNDER REVIEW
{json.dumps(extraction, indent=2)[:12000]}

Return JSON:
{{
  "verdict": "clean|minor_issues|major_issues",
  "items": [
    {{"claim": "which figure", "status": "confirmed|wrong|unsupported",
      "reason": "", "correct_value": null}}
  ],
  "fabrication_check": "did the extraction claim a disaggregation the report does not provide? explain",
  "sum_check": "do segment revenues reconcile to total revenue?"
}}""")


# ------------------------------------------------------- derivation (in code)

@dataclass
class DerivedExposure:
    ticker: str
    driver_id: str
    kind: str
    value: float
    source_document: str = ""
    page: str = ""
    quote: str = ""
    financial_year: str = ""
    confidence: float = 0.0
    derivation: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# Maps a segment label to the driver it evidences. Deliberately conservative:
# only unambiguous mappings. "Local sales" for a cement company does NOT map to
# a North/South driver, because local sales spans both zones.
SEGMENT_DRIVER_MAP = {
    "export": {"cement": "cement_exports", "textile": "textile_exports"},
    "north": {"cement": "cement_dispatch_north"},
    "south": {"cement": "cement_dispatch_south"},
}

COST_DRIVER_MAP = {
    "coal": "coal_price_imported",
    "fuel": "hsd_price",
    "diesel": "hsd_price",
    "raw milk": "raw_milk_price",
    "milk": "raw_milk_price",
    "feed": "animal_feed_price",
    "fodder": "animal_feed_price",
    "packing": "packaging_cost_index",
    "packaging": "packaging_cost_index",
    "cotton": "cotton_price_local",
    "scrap": "scrap_price",
    "gas": "wellhead_gas_price",
}


def derive_exposures(extraction: dict, sector_hint: str = "") -> list[DerivedExposure]:
    """
    Compute exposure shares FROM the extracted absolute figures.

    This is where the arithmetic lives. The models supplied revenue lines; this
    function divides. If a model had done the division nobody could check it.
    """
    out: list[DerivedExposure] = []
    doc = extraction.get("source_document", "")
    fy = extraction.get("financial_year", "")
    total_rev = extraction.get("total_revenue") or 0
    total_cos = extraction.get("total_cost_of_sales") or 0
    sector = (sector_hint or "").lower()

    # --- revenue shares
    for seg in extraction.get("segments", []):
        name = (seg.get("name") or "").lower()
        rev = seg.get("revenue")
        if not rev or not total_rev:
            continue
        driver = None
        for key, mapping in SEGMENT_DRIVER_MAP.items():
            if key in name:
                for sec_key, did in mapping.items():
                    if sec_key in sector:
                        driver = did
                        break
        if not driver:
            continue
        share = rev / total_rev
        out.append(DerivedExposure(
            ticker=extraction.get("ticker", ""), driver_id=driver,
            kind="revenue_share", value=round(share, 4),
            source_document=doc, page=str(seg.get("page", "")),
            quote=seg.get("quote", ""), financial_year=fy, confidence=0.85,
            derivation=f"{rev:,.0f} / {total_rev:,.0f} = {share:.2%} "
                       f"(segment '{seg.get('name')}')"))

    # --- cost shares
    for line in extraction.get("cost_of_sales", []):
        label = (line.get("line") or "").lower()
        amt = line.get("amount")
        if not amt or not total_cos:
            continue
        driver = next((d for k, d in COST_DRIVER_MAP.items() if k in label), None)
        if not driver:
            continue
        share = amt / total_cos
        out.append(DerivedExposure(
            ticker=extraction.get("ticker", ""), driver_id=driver,
            kind="cost_share", value=round(share, 4),
            source_document=doc, page=str(line.get("page", "")),
            quote=line.get("quote", ""), financial_year=fy, confidence=0.85,
            derivation=f"{amt:,.0f} / {total_cos:,.0f} = {share:.2%} "
                       f"(cost line '{line.get('line')}')"))
    return out


# ----------------------------------------------------------- reconciliation

MATERIAL_DIVERGENCE = 0.20  # 20% relative gap triggers human review


def reconcile(ticker: str, derived: list[DerivedExposure]) -> list[dict]:
    """
    Compare each document-derived exposure against the standing prior.

    Divergence is the interesting output, not agreement. A prior that matches the
    document is mildly reassuring; a prior that is 40% off is a number that has
    been silently distorting every impact estimate for that company.
    """
    priors = {(e.driver_id, e.kind): e for e in exposures_for(ticker)}
    rows = []
    for d in derived:
        p = priors.get((d.driver_id, d.kind))
        prior_val = p.value if p else None
        if prior_val:
            div = abs(d.value - prior_val) / abs(prior_val)
            if div <= MATERIAL_DIVERGENCE:
                status = "confirmed"
            else:
                status = "revised"
        else:
            div, status = None, "new"
        rows.append({
            "ticker": ticker, "driver_id": d.driver_id, "kind": d.kind,
            "derived": d.value, "prior": prior_val, "divergence": div,
            "status": status, "page": d.page, "quote": d.quote,
            "derivation": d.derivation,
            "action": ("promote derived value, retire prior"
                       if status in ("revised", "new")
                       else "prior validated — raise confidence"),
        })

    # Priors with no documentary support are the dangerous residue.
    covered = {(d.driver_id, d.kind) for d in derived}
    for (did, kind), p in priors.items():
        if (did, kind) not in covered:
            rows.append({
                "ticker": ticker, "driver_id": did, "kind": kind,
                "derived": None, "prior": p.value, "divergence": None,
                "status": "unverifiable",
                "action": "NOT evidenced by this document — keep confidence low "
                          "or source from elsewhere (company presentation, "
                          "APCMA/PAMA data, management commentary)",
            })
    return rows


def store_evidence(rows: list[dict], document: str, reviewer: str = "auto") -> int:
    con = db()
    con.executescript(VERIFY_SCHEMA)
    n = 0
    now = datetime.now(timezone.utc).isoformat()
    for r in rows:
        con.execute(
            "INSERT OR REPLACE INTO exposure_evidence (ticker, driver_id, kind, "
            "derived_value, prior_value, divergence, status, document, page, "
            "quote, challenge, reviewed_by, created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (r["ticker"], r["driver_id"], r["kind"], r.get("derived"),
             r.get("prior"), r.get("divergence"), r["status"], document,
             r.get("page", ""), r.get("quote", ""), r.get("challenge", ""),
             reviewer, now))
        n += 1
    con.commit()
    con.close()
    return n


def verify_from_report(pdf_path: str, ticker: str, sector: str) -> dict:
    """
    Full grounded pipeline: extract -> challenge -> derive -> reconcile.

    Both model passes read the SAME document. Neither is asked what it thinks the
    exposure is; both are asked what the document says.
    """
    extraction = extract_segments(pdf_path, ticker)
    extraction["source_document"] = Path(pdf_path).name
    if extraction.get("error"):
        return {"error": extraction["error"]}

    audit = challenge_extraction(pdf_path, extraction)

    # A challenger finding fabrication invalidates the derivation. Proceeding
    # would launder an invented number into a "verified" exposure — the exact
    # failure this design exists to prevent.
    if audit.get("verdict") == "major_issues":
        return {
            "ticker": ticker, "extraction": extraction, "audit": audit,
            "derived": [], "reconciliation": [],
            "halted": "Challenger reported major issues. Derivation stopped — "
                      "resolve the audit findings before promoting anything.",
        }

    derived = derive_exposures(extraction, sector)
    recon = reconcile(ticker, derived)
    store_evidence(recon, Path(pdf_path).name)

    return {
        "ticker": ticker, "sector": sector,
        "financial_year": extraction.get("financial_year"),
        "extraction": extraction, "audit": audit,
        "derived": [d.to_dict() for d in derived],
        "reconciliation": recon,
        "not_disclosed": extraction.get("not_disclosed", []),
    }


# --------------------------------------------- where debate IS appropriate

BULL_SYS = """You argue the constructive case on a Pakistani listed company.

You are given a FIXED set of verified figures. You may not introduce any number \
not in that set, and you may not recompute anything. Argue from the supplied \
facts only.

Make the strongest honest case. Do not overstate; a bull case built on a \
misreading is useless to the reader. Where the bear case is obviously stronger on \
a point, concede it."""

BEAR_SYS = """You argue the sceptical case on a Pakistani listed company.

You are given a FIXED set of verified figures. You may not introduce any number \
not in that set, and you may not recompute anything.

Make the strongest honest case. Concede where the numbers genuinely do not \
support your position."""

ADJUDICATE_SYS = """You are reconciling a bull and bear case on the same fixed \
figures.

Your output is NOT a verdict on the stock. It is a map of the disagreement:

1. What do both sides AGREE on? (usually the most reliable content)
2. What do they genuinely DISAGREE on, and is the disagreement about a FACT, an \
INTERPRETATION, or a FORECAST? Label each.
3. Which disagreements are RESOLVABLE with data you don't have — name the \
specific disclosure that would settle it.
4. Did either side introduce a figure not in the supplied set? Name it. This is \
a disqualifying error.

Issue no recommendation. The disagreement itself is the deliverable."""


def debate_interpretation(ticker: str, verified_facts: dict) -> dict:
    """
    Multi-agent debate used CORRECTLY: interpretation of fixed facts.

    Both agents receive the same verified figures and are forbidden from adding
    any. The output is a map of where they disagree and why — which is genuinely
    informative, because the disagreement locates the actual investment question.

    Contrast with using debate to ESTABLISH facts, which this module refuses to
    do: models sharing training data produce correlated errors, so their
    agreement is not evidence.
    """
    facts = json.dumps(verified_facts, indent=2, default=str)[:10000]

    def one(system: str) -> str:
        m = client.messages.create(
            model=MODEL, max_tokens=1800, system=system,
            messages=[{"role": "user",
                       "content": f"COMPANY: {ticker}\n\nVERIFIED FIGURES "
                                  f"(the only numbers you may use)\n{facts}"}])
        return "".join(b.text for b in m.content if b.type == "text")

    bull, bear = one(BULL_SYS), one(BEAR_SYS)

    adj = client.messages.create(
        model=MODEL, max_tokens=2000, system=ADJUDICATE_SYS,
        messages=[{"role": "user", "content":
                   f"VERIFIED FIGURES\n{facts}\n\nBULL CASE\n{bull}\n\n"
                   f"BEAR CASE\n{bear}"}])
    return {
        "ticker": ticker,
        "bull": bull, "bear": bear,
        "reconciliation": "".join(b.text for b in adj.content if b.type == "text"),
        "generated": datetime.now(timezone.utc).isoformat(),
    }
