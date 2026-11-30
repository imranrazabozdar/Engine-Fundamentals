"""Launch / token-structure scanner: holder concentration, deployment-block clustering,
mint and freeze authority, LP lock or burn.

Data sources (best effort, all optional):
  * DexScreener public API  -> pool liquidity (USD), market cap, DEX, pair age
  * Solana JSON-RPC         -> mint/freeze authority, supply, largest token accounts
  * Local holder JSON       -> any chain. [{"address", "balance", "first_block"?}, ...]
                               and LP holder JSON [{"address", "balance"}, ...]

Metrics:
  top10_holder_pct           top-10 balances / total supply * 100 (burn addresses excluded)
  initial_block_cluster_pct  share of supply held by wallets whose first receive is within
                             `window` blocks of the deployment block (needs first_block)
  lp_locked_pct              LP supply held by burn addresses or supplied lockers
  sellable_verified          Solana: freeze authority is null (no freeze risk)
                             EVM: None unless a contract audit is supplied
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import requests

DEXSCREENER = "https://api.dexscreener.com/latest/dex/tokens/{token}"
DEXSCREENER_PROFILES = "https://api.dexscreener.com/token-profiles/latest/v1"
DEXSCREENER_BOOSTS = "https://api.dexscreener.com/token-boosts/latest/v1"
PUBLIC_SOLANA_RPC = "https://api.mainnet-beta.solana.com"
DISCOVERY_CHAINS = ("base", "sol")
DEFAULT_MIN_LP_USD = 15_000.0
DEFAULT_MIN_LP_MCAP = 0.05
CHAIN_IDS = {"eth": "ethereum", "bsc": "bsc", "base": "base", "sol": "solana"}
BURN_ADDRESSES = {
    "0x000000000000000000000000000000000000dead",
    "0x0000000000000000000000000000000000000000",
    "11111111111111111111111111111111",
    "1nc1nerator11111111111111111111111111111111",
}
TIMEOUT = 30


def fetch_dexscreener(token: str, chain: str) -> dict | None:
    r = requests.get(DEXSCREENER.format(token=token), timeout=TIMEOUT)
    r.raise_for_status()
    pairs = [p for p in (r.json().get("pairs") or [])
             if p.get("chainId") == CHAIN_IDS.get(chain)]
    if not pairs:
        return None
    best = max(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0)
    return {
        "pair_address": best.get("pairAddress"),
        "dex": best.get("dexId"),
        "lp_usd": float((best.get("liquidity") or {}).get("usd") or 0),
        "market_cap_usd": float(best.get("marketCap") or best.get("fdv") or 0),
        "pair_created_at": best.get("pairCreatedAt"),
    }


def solana_rpc_url() -> str:
    """SOLANA_RPC_URL if set, otherwise the public mainnet endpoint."""
    return os.environ.get("SOLANA_RPC_URL") or PUBLIC_SOLANA_RPC


def solana_rpc(method: str, params: list, rpc_url: str | None = None):
    rpc_url = rpc_url or solana_rpc_url()
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    r = requests.post(rpc_url, json=body, timeout=TIMEOUT)
    r.raise_for_status()
    out = r.json()
    if "error" in out:
        raise RuntimeError(out["error"])
    return out["result"]


def solana_mint_status(mint: str, rpc_url: str | None = None) -> dict:
    info = solana_rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}], rpc_url)
    parsed = (((info or {}).get("value") or {}).get("data") or {}).get("parsed", {}).get("info", {})
    supply = int(parsed.get("supply", 0))
    decimals = int(parsed.get("decimals", 0))
    return {"mint_authority": parsed.get("mintAuthority"),
            "freeze_authority": parsed.get("freezeAuthority"),
            "supply": supply / 10**decimals if decimals >= 0 and supply else 0.0,
            "decimals": decimals}


def solana_token_supply(mint: str, rpc_url: str | None = None) -> float:
    """Total supply in UI units via getTokenSupply."""
    res = solana_rpc("getTokenSupply", [mint], rpc_url)["value"]
    return float(res.get("uiAmount") or 0.0)


def solana_top_holders(mint: str, rpc_url: str | None = None) -> list[dict]:
    """Largest token accounts via getTokenLargestAccounts (RPC returns up to 20)."""
    res = solana_rpc("getTokenLargestAccounts", [mint], rpc_url)["value"]
    return [{"address": a["address"], "balance": float(a.get("uiAmount") or 0)} for a in res]


def solana_concentration(mint: str, rpc_url: str | None = None) -> dict:
    """Top-10 holder share from getTokenLargestAccounts divided by getTokenSupply."""
    supply = solana_token_supply(mint, rpc_url)
    holders = solana_top_holders(mint, rpc_url)
    if supply <= 0:
        raise RuntimeError("token supply is zero or unavailable")
    return {"supply": supply, "holders": holders,
            "top10_holder_pct": top10_holder_pct(holders, supply),
            "rpc_url": rpc_url or solana_rpc_url()}


def top10_holder_pct(holders: list[dict], total_supply: float) -> float:
    if total_supply <= 0:
        raise ValueError("total_supply must be > 0")
    live = [h for h in holders if str(h.get("address", "")).lower() not in
            {b.lower() for b in BURN_ADDRESSES}]
    top = sorted((float(h["balance"]) for h in live), reverse=True)[:10]
    return sum(top) / total_supply * 100


def initial_block_cluster_pct(holders: list[dict], deploy_block: int, total_supply: float,
                              window: int = 0) -> float | None:
    if total_supply <= 0:
        raise ValueError("total_supply must be > 0")
    if not any("first_block" in h for h in holders):
        return None
    cluster = sum(float(h["balance"]) for h in holders
                  if "first_block" in h and 0 <= int(h["first_block"]) - deploy_block <= window)
    return cluster / total_supply * 100


def lp_locked_pct(lp_holders: list[dict], lockers: set[str] | None = None) -> float:
    locked_set = {a.lower() for a in (lockers or set())} | {b.lower() for b in BURN_ADDRESSES}
    total = sum(float(h["balance"]) for h in lp_holders)
    if total <= 0:
        return 0.0
    locked = sum(float(h["balance"]) for h in lp_holders
                 if str(h.get("address", "")).lower() in locked_set)
    return locked / total * 100


def load_json(path: str | None):
    if not path:
        return None
    return json.loads(Path(path).read_text())


def scan_token(token: str, chain: str, holders_json: str | None = None,
               lp_holders_json: str | None = None, lockers: set[str] | None = None,
               deploy_block: int | None = None, window: int = 0,
               total_supply: float | None = None) -> dict:
    if chain not in CHAIN_IDS:
        raise ValueError(f"unsupported chain {chain}; choose from {sorted(CHAIN_IDS)}")
    notes = []
    rec = {"token_address": token, "chain": chain, "pool_type": None, "lp_usd": None,
           "market_cap_usd": None, "lp_to_mcap_ratio": None, "top10_holder_pct": None,
           "initial_block_cluster_pct": None, "sellable_verified": None,
           "mint_authority": None, "freeze_authority": None, "lp_locked_pct": None,
           "notes": notes}

    try:
        pool = fetch_dexscreener(token, chain)
    except requests.RequestException as e:
        pool = None
        notes.append(f"dexscreener unavailable: {e}")
    if pool:
        rec.update({"pool_type": pool["dex"], "lp_usd": pool["lp_usd"],
                    "market_cap_usd": pool["market_cap_usd"],
                    "pair_address": pool["pair_address"]})
        if pool["market_cap_usd"] > 0:
            rec["lp_to_mcap_ratio"] = pool["lp_usd"] / pool["market_cap_usd"]
    elif not notes:
        notes.append("no DEX pair found on this chain")

    holders = load_json(holders_json)
    if chain == "sol":
        try:
            mint = solana_mint_status(token)
            rec["mint_authority"] = mint["mint_authority"]
            rec["freeze_authority"] = mint["freeze_authority"]
            rec["sellable_verified"] = mint["freeze_authority"] is None
            if holders is None:
                conc = solana_concentration(token)
                holders = conc["holders"]
                total_supply = total_supply or conc["supply"]
            total_supply = total_supply or mint["supply"]
        except (requests.RequestException, RuntimeError, KeyError) as e:
            notes.append(f"solana rpc unavailable: {e}")
    if holders is not None:
        if not total_supply:
            total_supply = sum(float(h["balance"]) for h in holders)
        rec["top10_holder_pct"] = top10_holder_pct(holders, total_supply)
        if deploy_block is not None:
            rec["initial_block_cluster_pct"] = initial_block_cluster_pct(
                holders, deploy_block, total_supply, window)
    else:
        notes.append("no holder data: pass --holders-json")

    lp_holders = load_json(lp_holders_json)
    if lp_holders is not None:
        rec["lp_locked_pct"] = lp_locked_pct(lp_holders, lockers)
    else:
        notes.append("no LP holder data: pass --lp-holders-json to measure lock/burn")
    return rec


# --- discovery ---------------------------------------------------------------
def fetch_price_usd(token: str, chain: str) -> float | None:
    """Current USD price from DexScreener's best pair on the chain."""
    r = requests.get(DEXSCREENER.format(token=token), timeout=TIMEOUT)
    r.raise_for_status()
    pairs = [p for p in (r.json().get("pairs") or []) if p.get("chainId") == CHAIN_IDS.get(chain)]
    if not pairs:
        return None
    best = max(pairs, key=lambda p: (p.get("liquidity") or {}).get("usd") or 0)
    price = best.get("priceUsd")
    return float(price) if price else None


def candidates_from_feeds(profiles: list[dict], boosts: list[dict],
                          chains: tuple[str, ...] = DISCOVERY_CHAINS) -> list[tuple[str, str]]:
    """Unique (chain, token) pairs from the profile and boost feeds, for the requested chains.

    DexScreener uses chainId 'solana' and 'base'. Our chain keys are 'sol' and 'base'.
    """
    dex_ids = {CHAIN_IDS[c] for c in chains if c in CHAIN_IDS}
    to_key = {v: k for k, v in CHAIN_IDS.items()}
    seen, out = set(), []
    for feed in (profiles or [], boosts or []):
        for item in feed:
            cid, addr = item.get("chainId"), item.get("tokenAddress")
            if cid not in dex_ids or not addr:
                continue
            key = (to_key[cid], addr if cid == "solana" else addr.lower())
            if key not in seen:
                seen.add(key)
                out.append(key)
    return out


def passes_filters(rec: dict, min_lp_usd: float = DEFAULT_MIN_LP_USD,
                   min_lp_mcap: float = DEFAULT_MIN_LP_MCAP) -> tuple[bool, str]:
    """Discovery filter. Returns (ok, reason). Missing data fails the check."""
    lp = rec.get("lp_usd")
    if lp is None:
        return False, "no pool liquidity data"
    if lp < min_lp_usd:
        return False, f"lp_usd {lp:,.0f} < {min_lp_usd:,.0f}"
    ratio = rec.get("lp_to_mcap_ratio")
    if ratio is None:
        return False, "no market cap data (LP/MCap unknown)"
    if ratio < min_lp_mcap:
        return False, f"lp/mcap {ratio:.4f} < {min_lp_mcap}"
    return True, "ok"


def fetch_feeds() -> tuple[list[dict], list[dict]]:
    prof = requests.get(DEXSCREENER_PROFILES, timeout=TIMEOUT)
    prof.raise_for_status()
    boost = requests.get(DEXSCREENER_BOOSTS, timeout=TIMEOUT)
    boost.raise_for_status()
    return prof.json(), boost.json()


def discover(min_lp_usd: float = DEFAULT_MIN_LP_USD, min_lp_mcap: float = DEFAULT_MIN_LP_MCAP,
             limit: int = 30, chains: tuple[str, ...] = DISCOVERY_CHAINS,
             profiles: list[dict] | None = None, boosts: list[dict] | None = None,
             scan=None) -> dict:
    """Scan the newest DexScreener profile and boost tokens on Base and Solana.

    Returns {"qualified": [...], "rejected": [{...reason}], "scanned": n}.
    `scan` is injectable for tests; it defaults to scan_token.
    """
    if profiles is None or boosts is None:
        profiles, boosts = fetch_feeds()
    cands = candidates_from_feeds(profiles, boosts, chains)[:limit]
    scan = scan or scan_token
    qualified, rejected = [], []
    for chain, token in cands:
        try:
            rec = scan(token, chain)
        except Exception as e:  # keep scanning other tokens
            rejected.append({"token_address": token, "chain": chain,
                             "reason": f"scan failed: {type(e).__name__}: {e}"})
            continue
        ok, reason = passes_filters(rec, min_lp_usd, min_lp_mcap)
        if ok:
            qualified.append(rec)
        else:
            rejected.append({"token_address": token, "chain": chain, "reason": reason})
    return {"qualified": qualified, "rejected": rejected, "scanned": len(cands)}
