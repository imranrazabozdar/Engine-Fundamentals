"""
The news -> driver bridge.

THIS IS THE PIECE THAT WAS MISSING. Until now `analyze.py` scored news sentiment
and `exposure.py` modelled driver impacts, and the two never spoke. Sentiment
scoring alone answers "is this article positive for cement?" — which is the
question the whole driver-exposure design exists to replace.

What this module does: read an article, TRANSCRIBE any quantified driver values
out of it, and hand them to the deterministic engine.

    Article text:  "APCMA data showed North zone local dispatches of 2.41mn tons
                    in July, down 12.3% year-on-year..."
                              |
                              v  (LLM: transcription only)
    Observation(driver_id="cement_dispatch_north", as_of="2026-07-31",
                value=2.41, unit="mn tons", yoy_change=-0.123, source="APCMA")
                              |
                              v  (code: deterministic)
    MLCF -Rs3,272mn EBIT (-21.8%), DGKC -18.5%, LUCK -9.7%

The model never decides who benefits. It reads numbers out of prose. Every
downstream figure comes from exposure.py, which is unit-tested.

WHAT THE MODEL MUST NOT DO HERE
  - infer a value not stated in the text
  - convert a qualitative statement into a number ("demand was weak" -> -0.10)
  - name affected companies
  - estimate an impact

An article with no quantities yields NO observations. That is the correct and
common outcome; most business journalism contains no extractable driver value.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Optional

from anthropic import Anthropic

from .drivers import BY_ID, REGISTRY, Observation, record
from .ingest import db

client = Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
TRIAGE_MODEL = "claude-haiku-4-5-20251001"
EXTRACT_MODEL = "claude-sonnet-5"


def _registry_block() -> str:
    lines = []
    for d in REGISTRY:
        lines.append(f"- {d.driver_id} | {d.name} | unit: {d.unit} | "
                     f"kind: {d.kind} | source usually: {d.source}")
    return "\n".join(lines)


TRIAGE_SYS = """You screen Pakistani business news for QUANTIFIED data about \
economic drivers.

Answer YES only if the article states a specific NUMBER for something like: \
production or dispatch volumes, offtake, sales units, commodity or fuel prices, \
interest rates, exchange rates, inflation, flood extent, or a named policy \
reaching a specific approval stage.

Answer NO for: opinion, general commentary, company results (handled elsewhere), \
articles that only describe direction without figures ("demand remained weak"), \
and anything with no extractable number.

Reply with exactly one word: YES or NO."""


EXTRACT_SYS = """You transcribe quantified economic data from Pakistani business \
news into structured driver observations. You are a transcriber, not an analyst.

ABSOLUTE RULES:

1. TRANSCRIBE ONLY WHAT IS STATED. If the article does not give a number, emit \
nothing. Never convert qualitative language into a figure — "dispatches fell \
sharply" is NOT -0.15. Return an empty array rather than inventing a value.

2. NEVER NAME COMPANIES. You do not decide who is affected, in which direction, \
or by how much. That is computed downstream from a verified exposure model. Any \
company name in your output is an error.

3. MATCH TO THE REGISTRY. Only use driver_id values from the supplied registry. \
If an article reports something real that has no matching driver_id, put it in \
`unmapped` with a description — do not force it into an ill-fitting driver.

4. UNITS MUST MATCH the registry entry for that driver. Convert if the article \
uses different units and record the conversion in `note`. If you cannot convert \
confidently, emit nothing for that driver.

5. CHANGES ARE FRACTIONS, not percentages. A 12.3% decline is -0.123.

6. DATE THE OBSERVATION to the period the DATA refers to, not the publication \
date. "July dispatches" reported in August is as_of 2026-07-31.

7. DISTINGUISH LEVEL FROM CHANGE. If the article gives both, record both. If it \
gives only a change, leave `value` null and populate `yoy_change` or `mom_change`.

8. POLICY STAGES use this ladder: 0 = announced/proposed, 1 = draft circulated, \
2 = ECC or equivalent committee approved, 3 = cabinet ratified / notified, \
4 = agreements signed or capex committed. Read carefully — "approved by ECC \
subject to cabinet ratification" is stage 2, NOT stage 3. This distinction \
matters enormously and is frequently blurred in reporting.

9. CONFIDENCE reflects transcription certainty only: 0.9 for a clearly stated \
official figure, 0.5 where you had to interpret phrasing, below 0.4 do not emit.

Output ONLY a JSON object. No prose, no fences."""


def triage(title: str, summary: str) -> bool:
    if not client.api_key:
        return False
    r = client.messages.create(
        model=TRIAGE_MODEL, max_tokens=5, system=TRIAGE_SYS,
        messages=[{"role": "user", "content": f"{title}\n\n{summary[:1500]}"}])
    return r.content[0].text.strip().upper().startswith("YES")


def extract_observations(title: str, body: str, url: str,
                         published: str) -> dict:
    prompt = f"""ARTICLE
Published: {published}
Title: {title}
URL: {url}

Body:
{body[:8000]}

DRIVER REGISTRY — use only these driver_id values
{_registry_block()}

Return JSON:
{{
  "observations": [
    {{
      "driver_id": "cement_dispatch_north",
      "as_of": "2026-07-31",
      "value": 2.41,
      "unit": "mn tons",
      "yoy_change": -0.123,
      "mom_change": null,
      "source": "APCMA",
      "confidence": 0.9,
      "quote": "under 15 words from the article supporting this",
      "note": "any unit conversion applied"
    }}
  ],
  "unmapped": [
    {{"description": "quantified thing with no matching driver_id",
      "value": 0, "unit": "", "quote": ""}}
  ]
}}

If the article contains no quantified driver data, return empty arrays."""

    r = client.messages.create(
        model=EXTRACT_MODEL, max_tokens=2500, system=EXTRACT_SYS,
        messages=[{"role": "user", "content": prompt}])
    raw = "".join(b.text for b in r.content if b.type == "text")
    raw = raw.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"observations": [], "unmapped": [],
                "error": "unparseable model output"}


# ------------------------------------------------------------- validation

# Plausibility bounds. An extraction outside these is almost certainly a units
# error or a misread, and is rejected rather than stored. Cheap, and it catches
# the failure mode that would otherwise silently poison every downstream impact.
PLAUSIBLE = {
    "cement_dispatch_north": (0.5, 6.0),
    "cement_dispatch_south": (0.1, 3.0),
    "cement_exports": (0.0, 2.5),
    "hsd_price": (100.0, 500.0),
    "mogas_price": (100.0, 500.0),
    "brent_crude": (20.0, 200.0),
    "coal_price_imported": (50.0, 400.0),
    "policy_rate": (5.0, 30.0),
    "kibor_6m": (5.0, 30.0),
    "pkr_usd": (150.0, 500.0),
    "cpi_yoy": (-5.0, 50.0),
    "urea_offtake": (0.0, 1.5),
    "raw_milk_price": (100.0, 500.0),
    "flood_severity": (0.0, 5.0),
    "refinery_policy_status": (0.0, 4.0),
    "bonded_storage_status": (0.0, 4.0),
    "opd_deregulation_status": (0.0, 4.0),
    "imf_review_status": (0.0, 3.0),
}

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def validate_observation(o: dict) -> tuple[bool, str]:
    did = o.get("driver_id")
    if did not in BY_ID:
        return False, f"unknown driver_id '{did}'"
    if not DATE_RE.match(str(o.get("as_of", ""))):
        return False, f"as_of not an ISO date: {o.get('as_of')}"
    if o.get("confidence", 0) < 0.4:
        return False, "confidence below 0.4 threshold"

    val, yoy = o.get("value"), o.get("yoy_change")
    if val is None and yoy is None and o.get("mom_change") is None:
        return False, "no value and no change — nothing to record"

    if val is not None and did in PLAUSIBLE:
        lo, hi = PLAUSIBLE[did]
        if not (lo <= val <= hi):
            return False, (f"value {val} outside plausible range "
                           f"[{lo}, {hi}] for {did} — likely a units error")

    for k in ("yoy_change", "mom_change"):
        c = o.get(k)
        if c is not None and abs(c) > 3.0:
            return False, (f"{k}={c} implies a >300% move — probably a "
                           "percentage entered as a fraction")

    unit = (o.get("unit") or "").strip().lower()
    expected = BY_ID[did].unit.strip().lower()
    if unit and expected and unit != expected:
        return False, f"unit '{unit}' does not match registry unit '{expected}'"

    return True, ""


def ingest_article(title: str, body: str, url: str, published: str,
                   dry_run: bool = False) -> dict:
    """Full pipeline for one article. Returns what was accepted and rejected."""
    if not triage(title, body):
        return {"triaged_out": True, "accepted": [], "rejected": []}

    data = extract_observations(title, body, url, published)
    accepted, rejected = [], []

    for o in data.get("observations", []):
        ok, why = validate_observation(o)
        if not ok:
            rejected.append({"observation": o, "reason": why})
            continue
        obs = Observation(
            driver_id=o["driver_id"], as_of=o["as_of"],
            value=o.get("value") if o.get("value") is not None else 0.0,
            unit=o.get("unit", ""), yoy_change=o.get("yoy_change"),
            mom_change=o.get("mom_change"),
            source=o.get("source", ""), source_url=url,
            confidence=o.get("confidence", 0.5))
        if not dry_run:
            record(obs)
        accepted.append({**obs.to_dict(), "quote": o.get("quote", "")})

    return {
        "triaged_out": False,
        "accepted": accepted,
        "rejected": rejected,
        "unmapped": data.get("unmapped", []),
    }


def run(limit: int = 50, dry_run: bool = False) -> None:
    """Process stored, deduplicated articles into driver observations."""
    con = db()
    rows = con.execute(
        "SELECT id, title, summary, url, published FROM articles "
        "WHERE dup_of IS NULL ORDER BY published DESC LIMIT ?", (limit,)
    ).fetchall()
    con.close()

    tot_acc = tot_rej = tot_skip = 0
    for _aid, title, summary, url, published in rows:
        res = ingest_article(title, summary, url, published, dry_run)
        if res["triaged_out"]:
            tot_skip += 1
            continue
        for a in res["accepted"]:
            print(f"  + {a['driver_id']:28} {a['as_of']}  "
                  f"val={a['value']} yoy={a['yoy_change']}  [{a['source']}]")
        for r in res["rejected"]:
            print(f"  - REJECTED {r['observation'].get('driver_id')}: {r['reason']}")
        tot_acc += len(res["accepted"])
        tot_rej += len(res["rejected"])

    print(f"\n{tot_acc} observations accepted, {tot_rej} rejected, "
          f"{tot_skip} articles had no quantified data.")


if __name__ == "__main__":
    import sys
    run(dry_run="--dry-run" in sys.argv)
