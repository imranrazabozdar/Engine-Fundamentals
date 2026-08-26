"""
Scenario engine — the "if X happens, who benefits?" part.

This is the piece that is most fun to build and most dangerous to trust, so the
design deliberately makes the model argue against itself.

Structure of every scenario run:

  1. RETRIEVE  - pull the recent scored corpus relevant to the scenario's themes,
                 so the model reasons over your actual collected evidence rather
                 than its training-data memory of Pakistan.
  2. TRANSMIT  - force an explicit causal chain from event to P&L line. No chain,
                 no call.
  3. RED TEAM  - a second call whose only job is to attack the first call's
                 conclusions. Findings that survive are worth more.

An LLM will always produce a plausible-sounding winner list. Plausibility is not
evidence. The red-team pass is what stops this being a story generator.

Run:  python -m psxwatch.scenario "Strait of Hormuz fully reopens and freight
      rates normalise"
"""

from __future__ import annotations

import json
import os
import sys
from datetime import datetime, timedelta, timezone

from anthropic import Anthropic

from .ingest import db
from .universe import UNIVERSE, profile_block

client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
MODEL = "claude-sonnet-5"

ALL_TICKERS = [c.ticker for c in UNIVERSE]


def recent_context(days: int = 45, limit: int = 120) -> str:
    """Recent deduplicated, scored headlines as grounding evidence."""
    con = db()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    rows = con.execute(
        "SELECT a.published, a.source_name, a.title, s.ticker, s.direction, "
        "s.mechanism FROM articles a JOIN scores s ON s.article_id = a.id "
        "WHERE a.published > ? AND s.ticker != '_TRIAGED_OUT' "
        "ORDER BY a.published DESC LIMIT ?", (since, limit)
    ).fetchall()
    con.close()
    return "\n".join(
        f"[{p[:10]}] {src} | {t} | {tick}:{d} | {m}"
        for p, src, t, tick, d, m in rows
    ) or "(no scored corpus yet — run ingest and analyze first)"


ANALYSIS_SYS = """You are a Pakistan equity strategist running a scenario analysis.

You will be given a hypothetical event, profiles of PSX-listed companies, and a \
corpus of recently collected news that has already been scored.

Produce a causal analysis. For each company you believe is materially affected, \
you must supply a TRANSMISSION CHAIN: the explicit step-by-step path from the \
event to a named line in that company's accounts. A chain with a missing link is \
a chain you must not publish — omit the company instead.

Critical constraints:

- Distinguish FIRST-ORDER (the company's own economics change directly) from \
SECOND-ORDER (a customer, supplier, or competitor's economics change first). \
Second-order calls get materially lower confidence.

- Consider LOSERS explicitly. Scenario analyses that produce only winners are \
almost always wrong. Every macro shift redistributes; name who pays.

- Consider the possibility that the answer is "no listed company benefits \
meaningfully." For many Pakistani policy events the value accrues to unlisted \
entities, state bodies, or foreign counterparties. Say so when true.

- Note where the scenario is ALREADY PARTLY DISCOUNTED by the market.

- Flag any conclusion that depends on facts NOT present in the supplied corpus. \
Label these `unverified`.

Output ONLY a JSON object:
{
  "scenario_restated": "your precise reading of the hypothetical",
  "key_uncertainties": ["..."],
  "winners": [{"ticker":"","order":"first|second","chain":["step","step"],
               "line_item":"","confidence":0.0,"unverified":["..."]}],
  "losers":  [{"ticker":"","order":"first|second","chain":["step"],
               "line_item":"","confidence":0.0,"unverified":["..."]}],
  "no_material_effect": ["TICKER"],
  "value_accrues_offmarket": "who captures the gain that is not listed"
}"""

REDTEAM_SYS = """You are a skeptical risk officer reviewing a colleague's scenario \
analysis. Your job is to find what is wrong with it. You are rewarded for finding \
flaws, not for agreeing.

For each claimed winner and loser, check:
  - Is the transmission chain actually complete, or does a step assume something?
  - Is the direction sign right, or could the effect reverse? (e.g. lower crude \
prices help a marketer's volumes but cause inventory LOSSES on existing stock)
  - Is the timing plausible given how slowly Pakistani infrastructure is built \
and how often approved policies stall?
  - Is the company's exposure actually large enough to move earnings, or is the \
affected segment 3% of revenue?
  - Is this already consensus?

Output ONLY JSON:
{
  "surviving": [{"ticker":"","why_it_holds":""}],
  "weakened":  [{"ticker":"","flaw":"","severity":"minor|major"}],
  "rejected":  [{"ticker":"","reason":""}],
  "missed":    [{"ticker":"","why":""}],
  "overall_verdict": "one paragraph"
}"""


def _json_call(system: str, prompt: str, max_tokens: int = 4000) -> dict:
    r = client.messages.create(
        model=MODEL, max_tokens=max_tokens, system=system,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = "".join(b.text for b in r.content if b.type == "text")
    raw = raw.replace("```json", "").replace("```", "").strip()
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"error": "unparseable", "raw": raw[:2000]}


def analyse(scenario: str) -> dict:
    corpus = recent_context()

    first = _json_call(ANALYSIS_SYS, f"""SCENARIO
{scenario}

COMPANY UNIVERSE
{profile_block(ALL_TICKERS)}

RECENT SCORED NEWS CORPUS (your evidence base)
{corpus}""")

    red = _json_call(REDTEAM_SYS, f"""SCENARIO
{scenario}

COLLEAGUE'S ANALYSIS
{json.dumps(first, indent=2)}

COMPANY UNIVERSE
{profile_block(ALL_TICKERS)}

CORPUS
{corpus}""")

    return {"scenario": scenario, "analysis": first, "red_team": red,
            "generated": datetime.now(timezone.utc).isoformat()}


def pretty(res: dict) -> None:
    a, r = res.get("analysis", {}), res.get("red_team", {})
    print("=" * 70)
    print("SCENARIO:", res["scenario"])
    print("=" * 70)
    print("\nRestated:", a.get("scenario_restated", "-"))

    for bucket, label in (("winners", "POTENTIAL WINNERS"),
                          ("losers", "POTENTIAL LOSERS")):
        print(f"\n{label}")
        for w in a.get(bucket, []):
            print(f"  {w['ticker']:8} [{w.get('order')}] conf={w.get('confidence')}")
            for i, step in enumerate(w.get("chain", []), 1):
                print(f"      {i}. {step}")
            print(f"      -> {w.get('line_item')}")
            if w.get("unverified"):
                print(f"      ?? unverified: {'; '.join(w['unverified'])}")

    print("\nOFF-MARKET VALUE CAPTURE:", a.get("value_accrues_offmarket", "-"))

    print("\n--- RED TEAM ---")
    for x in r.get("rejected", []):
        print(f"  REJECTED {x['ticker']}: {x['reason']}")
    for x in r.get("weakened", []):
        print(f"  WEAKENED [{x.get('severity')}] {x['ticker']}: {x['flaw']}")
    for x in r.get("surviving", []):
        print(f"  HOLDS    {x['ticker']}: {x['why_it_holds']}")
    print("\nVERDICT:", r.get("overall_verdict", "-"))


if __name__ == "__main__":
    q = " ".join(sys.argv[1:]) or \
        "The Strait of Hormuz fully reopens, freight and insurance rates normalise"
    pretty(analyse(q))
