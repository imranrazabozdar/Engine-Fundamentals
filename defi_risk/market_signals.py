"""Market-side token signals that complement the static source audit.

GoPlus bytecode/behaviour flags plus holder concentration that excludes DEX
pools, locked holders and burn addresses (the raw top-10 figure counts the LP
pair itself, which makes every thin pool look "98% concentrated").
Solana tokens use RugCheck's public summary plus mint/freeze authorities.

Every fetch is best-effort: failures return None, never raise.
"""
from __future__ import annotations

import requests

from defi_risk import launch_scanner as ls

RUGCHECK_URL = "https://api.rugcheck.xyz/v1/tokens/{mint}/report/summary"
TIMEOUT = 15

# GoPlus flag -> (output flag name, points). A "1" means the risk is present.
GOPLUS_FLAGS = {
    "is_honeypot": ("honeypot", 60),
    "cannot_sell_all": ("cannot_sell_all", 30),
    "hidden_owner": ("hidden_owner", 25),
    "owner_change_balance": ("owner_can_change_balance", 30),
    "can_take_back_ownership": ("can_reclaim_ownership", 20),
    "selfdestruct": ("selfdestruct", 20),
    "is_blacklisted": ("blacklist", 10),
    "transfer_pausable": ("transfer_pausable", 10),
    "slippage_modifiable": ("tax_modifiable", 10),
    "honeypot_with_same_creator": ("creator_made_honeypots", 25),
}
HIGH_TAX_PCT = 10.0
CONCENTRATED_PCT = 50.0
VERY_CONCENTRATED_PCT = 80.0
LOW_LP_LOCK_PCT = 50.0


def _f(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def holder_concentration(entry: dict) -> float | None:
    """Top-10 holder share in percent, excluding DEX pools, locked and burn holders."""
    holders = entry.get("holders")
    if not holders:
        return None
    pools = {str(d.get("pair", "")).lower() for d in entry.get("dex") or [] if d.get("pair")}
    burn = {a.lower() for a in ls.BURN_ADDRESSES}
    total = 0.0
    counted = 0
    for h in holders:
        addr = str(h.get("address", "")).lower()
        if addr in pools or addr in burn or str(h.get("is_locked")) == "1":
            continue
        pct = _f(h.get("percent"))
        if pct is None:
            continue
        total += pct
        counted += 1
        if counted == 10:
            break
    return round(total * 100, 2)


def evm_signals(entry: dict | None) -> dict:
    """Flags, score and context from a raw GoPlus EVM record."""
    if not entry:
        return {"status": "unknown", "flags": [], "score": 0, "reasons": []}
    flags, reasons, score = [], [], 0
    for key, (name, pts) in GOPLUS_FLAGS.items():
        if str(entry.get(key)) == "1":
            flags.append(name)
            score += pts
    base = ls.parse_goplus_evm(entry)
    buy, sell = base.get("buy_tax_pct"), base.get("sell_tax_pct")
    if max(buy or 0, sell or 0) >= HIGH_TAX_PCT:
        flags.append("high_tax")
        score += 15
        reasons.append(f"tax buy {buy}% / sell {sell}%")
    conc = holder_concentration(entry)
    if conc is not None and conc >= CONCENTRATED_PCT:
        flags.append("holder_concentration")
        score += 25 if conc >= VERY_CONCENTRATED_PCT else 10
        reasons.append(f"top-10 non-pool holders own {conc}%")
    lp = base.get("lp_locked_pct")
    if lp is not None and lp < LOW_LP_LOCK_PCT and entry.get("dex"):
        flags.append("lp_unlocked")
        score += 10
        reasons.append(f"only {lp}% of LP locked or burned")
    return {"status": "ok", "flags": flags, "score": min(score, 100), "reasons": reasons,
            "holderConcentrationPct": conc, "lpLockedPct": lp,
            "buyTaxPct": buy, "sellTaxPct": sell, "isHoneypot": base.get("is_honeypot")}


def rugcheck_summary(mint: str, timeout: int = TIMEOUT) -> dict | None:
    try:
        r = requests.get(RUGCHECK_URL.format(mint=mint), timeout=timeout)
        return r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        return None


def solana_signals(summary: dict | None, mint_status: dict | None) -> dict:
    """Flags and score for an SPL token from RugCheck plus mint/freeze authority.

    Issuer controls (mint/freeze authority) are reported as context, not
    weighted alone: regulated stablecoins keep both, and calling them
    critical is the false positive other scanners make.
    """
    if not summary and not mint_status:
        return {"status": "unknown", "flags": [], "score": 0, "reasons": []}
    flags, reasons, score = [], [], 0
    mint_status = mint_status or {}
    for r in (summary or {}).get("risks") or []:
        level, name = r.get("level"), r.get("name", "")
        pts = 20 if level == "danger" else 5 if level == "warn" else 0
        if pts:
            score += pts
            flags.append(name.lower().replace(" ", "_"))
            reasons.append(f"{name}" + (f": {r['value']}" if r.get("value") else ""))
    authorities = [k for k in ("mint_authority", "freeze_authority") if mint_status.get(k)]
    lp = _f((summary or {}).get("lpLockedPct"))
    return {"status": "ok", "flags": flags, "score": min(score, 100), "reasons": reasons,
            "issuerControls": authorities, "lpLockedPct": lp,
            "rugcheckScoreNormalised": (summary or {}).get("score_normalised")}


def verdict(score: float) -> str:
    """Single verdict for a combined score; never 'safe' while any flag is raised."""
    if score > 50:
        return "high"
    if score >= 15:
        return "medium"
    return "low"
