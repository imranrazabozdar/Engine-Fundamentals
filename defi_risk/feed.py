"""New-pairs feed: newest DexScreener tokens with a risk score and a tracked outcome.

Each run scores the newest tokens and keeps a small history (first price and
LP per token). On later runs, tokens seen before report how they have done
since first seen: price change, LP retention and an outcome label from
defi_risk.shadow.outcome_label.

All network calls are injected so the logic is testable offline.
"""
from __future__ import annotations

import time

from defi_risk import launch_scanner as ls
from defi_risk import market_signals as ms
from defi_risk.shadow import outcome_label

FEED_CHAINS = ("eth", "bsc", "base", "sol")
HISTORY_LIMIT = 2000  # tokens kept in history, newest first-seen kept


def candidates(profiles, boosts, chains) -> list[tuple[str, str]]:
    return ls.candidates_from_feeds(profiles, boosts, tuple(chains))


def market_for(chain: str, token: str, goplus_fn, rugcheck_fn, mint_fn) -> dict:
    try:
        if chain == "sol":
            return ms.solana_signals(rugcheck_fn(token), mint_fn(token))
        return ms.evm_signals(goplus_fn(token, chain))
    except Exception:  # market data is best-effort
        return ms.evm_signals(None)


def _pct_change(now, then):
    if now is None or not then:
        return None
    return round((now / then - 1) * 100, 2)


def build_record(chain: str, token: str, pair: dict, market: dict,
                 history: dict, now: int) -> dict:
    key = f"{chain}:{token}"
    seen = history.get(key)
    price, lp = pair.get("price_usd"), pair.get("lp_usd")
    if seen is None:
        seen = {"firstSeenAt": now, "price": price, "lp": lp}
        history[key] = seen
    seen["lastSeenAt"] = now
    price_chg = _pct_change(price, seen.get("price"))
    lp_ret = None if lp is None or not seen.get("lp") else round(lp / seen["lp"] * 100, 2)
    tracked = now - seen["firstSeenAt"] > 0
    outcome = outcome_label(price_chg, lp_ret, 1 if market.get("isHoneypot") == 1 else None,
                            market.get("lpLockedPct")) if tracked else None
    score = market.get("score", 0)
    level = ms.verdict(score)
    created = pair.get("pair_created_at")
    reasons = market.get("reasons", []) + [
        f.replace("_", " ") for f in market.get("flags", [])
        if f not in ("holder_concentration", "lp_unlocked", "high_tax")
        and f.replace("_", " ") not in " ".join(market.get("reasons", [])).lower()]
    summary = f"{level.upper()} {score:.0f}/100: " + ("; ".join(reasons) or "no red flags found")
    if outcome:
        summary += f". Since first seen: {outcome.replace('_', ' ')}"
    return {
        "chain": chain,
        "tokenAddress": token,
        "pairAddress": pair.get("pair_address"),
        "dex": pair.get("dex"),
        "pairCreatedAt": created,
        "ageHours": None if not created else round((now * 1000 - created) / 3_600_000, 1),
        "priceUsd": price,
        "liquidityUsd": lp,
        "marketCapUsd": pair.get("market_cap_usd"),
        "riskScore": score,
        "riskLevel": level,
        "riskStatus": market.get("status"),
        "flags": market.get("flags", []),
        "reasons": market.get("reasons", []),
        "holderConcentrationPct": market.get("holderConcentrationPct"),
        "lpLockedPct": market.get("lpLockedPct"),
        "buyTaxPct": market.get("buyTaxPct"),
        "sellTaxPct": market.get("sellTaxPct"),
        "issuerControls": market.get("issuerControls"),
        "firstSeenAt": seen["firstSeenAt"],
        "priceChangeSinceFirstSeenPct": price_chg if tracked else None,
        "lpRetentionPct": lp_ret if tracked else None,
        "outcome": outcome,
        "summary": summary + ". Not investment advice.",
        "dexscreenerUrl": f"https://dexscreener.com/{ls.CHAIN_IDS[chain]}/{pair.get('pair_address') or token}",
    }


TRACK_DAYS = 7


def run_feed(chains, max_tokens: int, min_liquidity_usd: float, history: dict,
             max_tracked: int = 0,
             feeds_fn=ls.fetch_feeds, pair_fn=ls.fetch_dexscreener,
             goplus_fn=ls.goplus_entry, rugcheck_fn=ms.rugcheck_summary,
             mint_fn=ls.solana_mint_status, now=None, sleeper=time.sleep) -> list[dict]:
    """Score up to max_tokens newest tokens, then re-check up to max_tracked tokens
    seen on earlier runs (within TRACK_DAYS) so their outcome is reported.
    Updates history in place."""
    now = int(now if now is not None else time.time())
    profiles, boosts = feeds_fn()
    out = []
    done = set()

    def score(chain, token):
        try:
            pair = pair_fn(token, chain)
        except Exception:
            pair = None
        if not pair:
            return None
        market = market_for(chain, token, goplus_fn, rugcheck_fn, mint_fn)
        sleeper(ls.PACING_SECONDS)
        return build_record(chain, token, pair, market, history, now)

    for chain, token in candidates(profiles, boosts, chains):
        if len(out) >= max_tokens:
            break
        key = f"{chain}:{token}"
        if key in history:  # already tracked: handled below
            continue
        try:
            pair = pair_fn(token, chain)
        except Exception:
            pair = None
        if not pair or (pair.get("lp_usd") or 0) < min_liquidity_usd:
            continue
        market = market_for(chain, token, goplus_fn, rugcheck_fn, mint_fn)
        out.append(build_record(chain, token, pair, market, history, now))
        done.add(key)
        sleeper(ls.PACING_SECONDS)

    tracked = sorted(
        (k for k, v in history.items() if k not in done and k.split(":", 1)[0] in chains
         and now - v.get("firstSeenAt", 0) <= TRACK_DAYS * 86400),
        key=lambda k: history[k].get("lastSeenAt", 0))[:max_tracked]
    for key in tracked:
        chain, token = key.split(":", 1)
        rec = score(chain, token)
        if rec:
            out.append(rec)
    return out


def trim_history(history: dict, limit: int = HISTORY_LIMIT) -> dict:
    if len(history) <= limit:
        return history
    keep = sorted(history.items(), key=lambda kv: kv[1].get("firstSeenAt", 0), reverse=True)[:limit]
    return dict(keep)
