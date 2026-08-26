"""
LLM scoring.

Two-stage, for cost reasons:

  Stage 1 (Haiku 4.5)  - triage. "Is this article materially about a PSX-listed
                         company's economics?" Kills ~70% of the volume for
                         roughly a twentieth of the price.
  Stage 2 (Sonnet 5)   - full impact scoring on survivors, with structured output.

The prompt design matters more than the model choice. Three things it enforces:

  1. EVIDENCE OR NOTHING. Every score must cite the span of the article that
     supports it. If the model can't cite, it must return neutral. This is the
     main defence against confident invention.
  2. PRICED-IN is scored separately from DIRECTION. "Good news" that everyone
     already knew is not a trade. Most naive news-sentiment systems conflate
     these and that is why they don't work.
  3. MECHANISM required. The model must name the P&L line affected. "Positive
     sentiment" is useless; "reduces working capital tied up in import LCs" is
     testable.

Run:  python -m psxwatch.analyze
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone

from anthropic import Anthropic

from .ingest import db
from .universe import BY_TICKER, profile_block

client = Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

TRIAGE_MODEL = "claude-haiku-4-5-20251001"
DEEP_MODEL = "claude-sonnet-5"

# --------------------------------------------------------------- stage 1

TRIAGE_SYS = """You triage Pakistani financial news for a PSX equity research pipeline.

Given a headline and summary, answer ONE question: does this article contain \
information that could plausibly change the expected future cash flows of a \
listed Pakistan Stock Exchange company?

Say NO to: routine price notifications with no margin content, opinion columns \
with no new fact, sports, politics without an economic mechanism, generic \
macro commentary, and articles that merely mention a company in passing.

Say YES to: regulatory decisions, policy changes, contract awards, capacity \
changes, tariff and margin decisions, results, credit events, supply \
disruptions, and commodity moves large enough to reset margins.

Respond with exactly one word: YES or NO."""


def triage(title: str, summary: str) -> bool:
    r = client.messages.create(
        model=TRIAGE_MODEL,
        max_tokens=5,
        system=TRIAGE_SYS,
        messages=[{"role": "user", "content": f"{title}\n\n{summary[:1500]}"}],
    )
    return r.content[0].text.strip().upper().startswith("YES")


# --------------------------------------------------------------- stage 2

DEEP_SYS = """You are a sell-side analyst covering the Pakistan Stock Exchange. \
You score news articles for company-level impact.

You will receive an article and profiles of candidate companies flagged by a \
crude keyword matcher. The matcher has HIGH RECALL and LOW PRECISION — many \
candidates will be irrelevant. Dropping them is the correct action, not a failure.

For each company that is GENUINELY materially affected, emit one object. If none \
are, return an empty array. An empty array is a good answer and is expected often.

Rules you must follow:

1. EVIDENCE. Every object needs an `evidence` field quoting the specific phrase \
from the article that supports your call, under 15 words. If you cannot quote \
supporting text, you may not score the company — omit it.

2. NO INFERENCE BEYOND THE ARTICLE. Do not use knowledge of events not in the \
text. If the article says a policy was approved, do not assume it was \
implemented.

3. SEPARATE direction from priced_in. A widely-trailed positive development that \
the market has anticipated for months is `direction: positive, priced_in: likely` \
and is NOT actionable. Be honest here; it is the most valuable field.

4. MECHANISM. Name the actual financial line item affected — gross refining \
margin, inventory gain, working capital, receivable days, throughput volume, \
FX translation, regulated return. Never write vague sentiment language.

5. SECOND-ORDER effects are allowed but must be labelled by lowering confidence \
and lengthening horizon. A policy benefiting foreign traders is not automatically \
positive for a listed local company.

6. MAGNITUDE 0-3: 0 = noise, 1 = marginal, 2 = meaningful to a quarter, \
3 = changes the investment case.

Output ONLY a JSON array. No prose, no markdown fences."""

DEEP_SCHEMA_HINT = """
[
  {
    "ticker": "CNERGY",
    "direction": "positive|negative|neutral|mixed",
    "magnitude": 0,
    "horizon": "immediate|weeks|quarters|years",
    "priced_in": "likely|partly|unlikely",
    "mechanism": "string, names the P&L or balance sheet line",
    "evidence": "under 15 words quoted from the article",
    "confidence": 0.0
  }
]
"""


def score_article(title: str, summary: str, url: str,
                  candidates: list[str]) -> list[dict]:
    prompt = f"""ARTICLE
Title: {title}
Source URL: {url}
Body: {summary[:6000]}

CANDIDATE COMPANIES (keyword prematch — prune aggressively)
{profile_block(candidates)}

Return JSON matching this shape:
{DEEP_SCHEMA_HINT}"""

    r = client.messages.create(
        model=DEEP_MODEL,
        max_tokens=2000,
        system=DEEP_SYS,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = "".join(b.text for b in r.content if b.type == "text")
    raw = raw.replace("```json", "").replace("```", "").strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        print(f"  ! unparseable model output for: {title[:60]}")
        return []

    # Guardrail: the model may hallucinate a ticker not in our universe.
    clean = []
    for o in data if isinstance(data, list) else []:
        if o.get("ticker") in BY_TICKER:
            clean.append(o)
        else:
            print(f"  ! dropped unknown ticker {o.get('ticker')!r}")
    return clean


# --------------------------------------------------------------- driver

def run(limit: int = 200) -> None:
    con = db()
    rows = con.execute(
        "SELECT id, title, summary, url, tickers FROM articles "
        "WHERE dup_of IS NULL AND tickers != '' "
        "AND id NOT IN (SELECT DISTINCT article_id FROM scores) "
        "ORDER BY published DESC LIMIT ?", (limit,)
    ).fetchall()

    print(f"{len(rows)} articles to analyse")
    kept = 0
    now = datetime.now(timezone.utc).isoformat()

    for aid, title, summary, url, ticks in rows:
        if not triage(title, summary):
            con.execute(
                "INSERT OR IGNORE INTO scores (article_id, ticker, direction, "
                "magnitude, confidence, model, scored_at) VALUES (?,?,?,?,?,?,?)",
                (aid, "_TRIAGED_OUT", "neutral", 0, 1.0, TRIAGE_MODEL, now))
            continue

        for o in score_article(title, summary, url, ticks.split(",")):
            con.execute(
                "INSERT OR REPLACE INTO scores (article_id, ticker, direction, "
                "magnitude, horizon, priced_in, mechanism, evidence, confidence, "
                "model, scored_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (aid, o["ticker"], o.get("direction"), o.get("magnitude", 0),
                 o.get("horizon"), o.get("priced_in"), o.get("mechanism"),
                 o.get("evidence"), o.get("confidence", 0.5), DEEP_MODEL, now))
            kept += 1
        con.commit()

    con.close()
    print(f"Wrote {kept} company-level scores.")


if __name__ == "__main__":
    run()
