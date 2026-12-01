"""Rule-based 0-100 score for Day-1 launch items. Heuristic triage, not a validated model.

Spam filter (score 0): guaranteed returns, risk-free claims, deposit-to-unlock, send-to-claim.
Points:
  freshness       <= 48h: +25   <= 7 days: +10
  low entry capital  ($0-$50 accessible)
      hn_show: +10 developer tool shown, +10 more if free / open source wording
      polymarket: +15 thin book (liquidity < 25k USD), +5 spread <= 0.02
      defillama_protocols: +15 early TVL (< 1M USD or none)
  verifiable funding or liquidity
      raises: +15 amount disclosed, +10 named lead investor
      protocols: +10 TVL reported, +5 source URL present
      polymarket: +10 liquidity >= 1k USD
      hn_show: +10 at least 10 points, +5 link present
  early subsidy / airdrop wording: +10
  relevance: Show HN items need DeFi, fintech or trading wording to earn any HN points
  DefiLlama protocols: early-TVL points need a known TVL; +10 only for a project URL
    supplied by the source (a DefiLlama fallback link earns nothing)
Total is capped at 100. Items below the spam filter are never scored above 0.
"""
from __future__ import annotations

import re
import time

SPAM_RE = re.compile(
    r"guarantee[ds]?\s+(roi|return|returns|profit|yield|income)|risk[\s-]?free|"
    r"100%\s*(return|roi|profit|guaranteed)|double your|triple your|1000x|x1000|"
    r"deposit\b.*\bunlock|unlock\b.*\bdeposit|send\b.*\bto (receive|claim)|"
    r"passive income guaranteed|connect (your )?wallet to claim",
    re.IGNORECASE,
)
FREE_RE = re.compile(r"\bfree\b|open[\s-]?source|no (signup|sign-up|credit card)", re.IGNORECASE)
# DeFi, fintech and trading wording. Hacker News items without it get no relevance points.
RELEVANT_RE = re.compile(
    r"\bdefi\b|\bdex\b|\bamm\b|swap|yield|staking|lending|borrow|stablecoin|on-?chain|crypto|"
    r"token|wallet|trading|trader|perp|liquidity|blockchain|web3|fintech|payments?|\bbank|broker|"
    r"\bfx\b|forex|exchange|options|derivativ|rwa|vault|tvl",
    re.IGNORECASE)
SUBSIDY_RE = re.compile(r"airdrop|points program|rev[\s-]?share|revenue share|affiliate|"
                        r"incentive|rewards? program", re.IGNORECASE)
NO_URL_PROTOCOL_CAP = 40
FRESH_H = 48
RECENT_H = 24 * 7


def spam_hit(item: dict) -> str | None:
    text = f"{item.get('title', '')} {item.get('summary', '')}"
    m = SPAM_RE.search(text)
    return m.group(0) if m else None


def is_relevant(item: dict) -> bool:
    """DeFi, fintech and trading items. DefiLlama and Polymarket are financial by definition."""
    if item.get("source") in ("defillama_protocols", "defillama_raises", "polymarket"):
        return True
    return bool(RELEVANT_RE.search(f"{item.get('title', '')} {item.get('summary', '')}"))


def score_item(item: dict, now: int | None = None) -> tuple[float, list[str], list[str]]:
    """Returns (score, reasons, flags). flags contains 'spam' when the filter fired."""
    now = now or int(time.time())
    hit = spam_hit(item)
    if hit:
        return 0.0, [f"spam filter matched '{hit}'"], ["spam"]

    score, reasons = 0.0, []
    src = item.get("source")
    pub = item.get("published_at")
    if pub is None:
        reasons.append("age unknown (no points)")
    else:
        age_h = (now - pub) / 3600
        if age_h <= FRESH_H:
            score += 25
            reasons.append(f"fresh: {age_h:.0f}h old (+25)")
        elif age_h <= RECENT_H:
            score += 10
            reasons.append(f"recent: {age_h / 24:.1f} days old (+10)")
        else:
            reasons.append(f"older than 7 days ({age_h / 24:.0f} days)")

    text = f"{item.get('title', '')} {item.get('summary', '')}"
    if src == "hn_show":
        if is_relevant(item):
            score += 10
            reasons.append("DeFi, fintech or trading tool shown on HN (+10)")
            if FREE_RE.search(text):
                score += 10
                reasons.append("free or open-source wording (+10)")
            if item.get("url"):
                score += 5
                reasons.append("link present (+5)")
        else:
            reasons.append("not DeFi, fintech or trading (no relevance points)")
        if (item.get("points") or 0) >= 10:
            score += 10
            reasons.append(f"{item.get('points')} points (+10)")
    elif src == "polymarket":
        liq = item.get("liquidity_usd")
        if liq is not None and liq < 25_000:
            score += 15
            reasons.append(f"thin book, liquidity {liq:,.0f} USD (+15)")
        spread = item.get("spread")
        if spread is not None and spread <= 0.02:
            score += 5
            reasons.append(f"tight spread {spread:.3f} (+5)")
        if liq is not None and liq >= 1_000:
            score += 10
            reasons.append("liquidity >= 1k USD (+10)")
    elif src == "defillama_protocols":
        tvl = item.get("tvl_usd")
        if tvl is not None and tvl < 1_000_000:
            score += 15
            reasons.append("early TVL under 1M USD (+15)")
        elif tvl is None:
            reasons.append("TVL unknown (no early-TVL points)")
        if tvl and tvl > 0:
            score += 10
            reasons.append("TVL reported (+10)")
        if item.get("url_verified"):
            score += 20
            reasons.append("project URL supplied by source (+20)")
        else:
            reasons.append("no project URL: score capped at 40")
    elif src == "defillama_raises":
        if (item.get("amount_musd") or 0) > 0:
            score += 15
            reasons.append("funding amount disclosed (+15)")
        if item.get("has_lead"):
            score += 10
            reasons.append("named lead investor (+10)")

    if SUBSIDY_RE.search(text):
        score += 10
        reasons.append("early subsidy or airdrop wording (+10)")

    if src == "defillama_protocols" and not item.get("url_verified"):
        score = min(score, NO_URL_PROTOCOL_CAP)  # below any listing with a verified URL
    return float(min(score, 100)), reasons, []
