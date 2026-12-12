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
import time
from collections import Counter
from pathlib import Path

import requests

DEXSCREENER = "https://api.dexscreener.com/latest/dex/tokens/{token}"
DEXSCREENER_PROFILES = "https://api.dexscreener.com/token-profiles/latest/v1"
DEXSCREENER_BOOSTS = "https://api.dexscreener.com/token-boosts/latest/v1"
PUBLIC_SOLANA_RPC = "https://api.mainnet-beta.solana.com"
DISCOVERY_CHAINS = ("base", "sol")
DEFAULT_MIN_LP_USD = 15_000.0
DEFAULT_MIN_LP_MCAP = 0.05
SAFE_MAX_SELL_TAX = 10.0
CHAIN_IDS = {"eth": "ethereum", "bsc": "bsc", "base": "base", "sol": "solana"}
BURN_ADDRESSES = {
    "0x000000000000000000000000000000000000dead",
    "0x0000000000000000000000000000000000000000",
    "11111111111111111111111111111111",
    "1nc1nerator11111111111111111111111111111111",
}
TIMEOUT = 30
PACING_SECONDS = 0.25          # minimum gap between requests to public endpoints
RETRY_BACKOFF_SECONDS = 2.0    # single retry after HTTP 429
_last_request = [0.0]


class RateLimited(RuntimeError):
    """A public endpoint kept answering HTTP 429 after the single retry."""


def _pace() -> None:
    wait = PACING_SECONDS - (time.monotonic() - _last_request[0])
    if wait > 0:
        time.sleep(wait)
    _last_request[0] = time.monotonic()


def _is_rate_limited(resp) -> bool:
    if getattr(resp, "status_code", 200) == 429:
        return True
    try:
        err = resp.json().get("error") or {}
    except (ValueError, AttributeError):
        return False
    return str(err.get("code")) == "429" if isinstance(err, dict) else False


def send_with_retry(send, limited=_is_rate_limited):
    """Paced request. On a rate-limit response wait RETRY_BACKOFF_SECONDS and retry once."""
    for attempt in range(2):
        _pace()
        resp = send()
        if not limited(resp):
            return resp
        if attempt == 0:
            time.sleep(RETRY_BACKOFF_SECONDS)
    raise RateLimited("HTTP 429 (rate limited) after one retry")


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
        "price_usd": float(best["priceUsd"]) if best.get("priceUsd") else None,
    }


def solana_rpc_url() -> str:
    """SOLANA_RPC_URL if set, otherwise the public mainnet endpoint."""
    return os.environ.get("SOLANA_RPC_URL") or PUBLIC_SOLANA_RPC


def solana_rpc(method: str, params: list, rpc_url: str | None = None):
    rpc_url = rpc_url or solana_rpc_url()
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    r = send_with_retry(lambda: requests.post(rpc_url, json=body, timeout=TIMEOUT))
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
        except RateLimited as e:
            rec["rate_limited_services"] = rec.get("rate_limited_services", []) + ["solana_rpc"]
            notes.append(f"solana rpc rate limited: {e}")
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

    try:
        gp = goplus_security(token, chain)
        if gp:
            rec["goplus_status"] = "ok"
            for k, v in gp.items():
                if v is not None and (rec.get(k) is None):
                    rec[k] = v
        else:
            rec["goplus_status"] = "no_record"
            notes.append("GoPlus has no record for this token")
    except RateLimited as e:
        rec["goplus_status"] = "rate_limited"
        notes.append(f"goplus rate limited: {e}")
    except (requests.RequestException, RuntimeError, ValueError) as e:
        rec["goplus_status"] = "error"
        notes.append(f"goplus unavailable: {e}")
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


REJECT_TEXT = {
    "scan_error": "scan failed",
    "missing_pair_data": "no DEX pair with liquidity data",
    "low_lp_usd": "liquidity below minimum",
    "missing_mcap_data": "no market cap data (LP/MCap unknown)",
    "low_lp_mcap": "LP/MCap below minimum",
    "goplus_honeypot": "GoPlus flags honeypot",
    "goplus_high_tax": "GoPlus sell tax above maximum",
    "goplus_rate_limited": "GoPlus rate limited; safety unknown (--safe-only)",
}


def reject_code(rec: dict, min_lp_usd: float = DEFAULT_MIN_LP_USD,
                min_lp_mcap: float = DEFAULT_MIN_LP_MCAP, safe_only: bool = False,
                max_sell_tax: float = SAFE_MAX_SELL_TAX) -> str | None:
    """First failing check as a stable code, or None if the token qualifies."""
    lp = rec.get("lp_usd")
    if lp is None:
        return "missing_pair_data"
    if lp < min_lp_usd:
        return "low_lp_usd"
    ratio = rec.get("lp_to_mcap_ratio")
    if ratio is None:
        return "missing_mcap_data"
    if ratio < min_lp_mcap:
        return "low_lp_mcap"
    if safe_only:
        if rec.get("goplus_status") in ("rate_limited", "error"):
            return "goplus_rate_limited"
        if rec.get("is_honeypot") == 1:
            return "goplus_honeypot"
        sell = rec.get("sell_tax_pct")
        if sell is not None and sell > max_sell_tax:
            return "goplus_high_tax"
    return None


def discover(min_lp_usd: float = DEFAULT_MIN_LP_USD, min_lp_mcap: float = DEFAULT_MIN_LP_MCAP,
             limit: int = 30, chains: tuple[str, ...] = DISCOVERY_CHAINS,
             profiles: list[dict] | None = None, boosts: list[dict] | None = None,
             scan=None, safe_only: bool = False) -> dict:
    """Scan the newest DexScreener profile and boost tokens on Base and Solana.

    Returns {"qualified", "rejected", "scanned", "tally", "signals"}.
      tally    : count per outcome (qualified, or each rejection code)
      signals  : rate-limit telemetry seen during the run (even when a token still qualified)
    `scan` is injectable for tests; it defaults to scan_token.
    """
    if profiles is None or boosts is None:
        profiles, boosts = fetch_feeds()
    cands = candidates_from_feeds(profiles, boosts, chains)[:limit]
    scan = scan or scan_token
    qualified, rejected = [], []
    tally: Counter = Counter()
    signals: Counter = Counter()
    for chain, token in cands:
        try:
            rec = scan(token, chain)
        except Exception as e:  # keep scanning other tokens
            code = "scan_error"
            rejected.append({"token_address": token, "chain": chain, "code": code,
                             "reason": f"scan failed: {type(e).__name__}: {e}"})
            tally[code] += 1
            continue
        for svc in rec.get("rate_limited_services", []):
            signals[f"{svc}_rate_limited"] += 1
        if rec.get("goplus_status") == "rate_limited":
            signals["goplus_rate_limited"] += 1
        code = reject_code(rec, min_lp_usd, min_lp_mcap, safe_only)
        if code is None:
            qualified.append(rec)
            tally["qualified"] += 1
        else:
            rejected.append({"token_address": token, "chain": chain, "code": code,
                             "reason": REJECT_TEXT[code]})
            tally[code] += 1
    return {"qualified": qualified, "rejected": rejected, "scanned": len(cands),
            "tally": dict(tally), "signals": dict(signals)}


# --- GoPlus Token Security ------------------------------------------------------------
GOPLUS_EVM = "https://api.gopluslabs.io/api/v1/token_security/{chain_id}?contract_addresses={token}"
GOPLUS_SOL = "https://api.gopluslabs.io/api/v1/solana/token_security?contract_addresses={token}"
GOPLUS_TOKEN = "https://api.gopluslabs.io/api/v1/token"
GOPLUS_CHAIN_ID = {"eth": 1, "base": 8453, "bsc": 56}
_goplus_token_cache: dict = {}


def _goplus_auth_header() -> dict:
    """Optional authenticated access: GOPLUS_APP_KEY + GOPLUS_APP_SECRET.

    Signs a timestamp with sha1(app_key + time + app_secret) and exchanges it for an access
    token. Without keys the public endpoints are used. Any failure falls back to public.
    """
    key = os.environ.get("GOPLUS_APP_KEY")
    secret = os.environ.get("GOPLUS_APP_SECRET")
    if not key or not secret:
        return {}
    if "token" in _goplus_token_cache:
        return {"Authorization": f"Bearer {_goplus_token_cache['token']}"}
    import hashlib
    import time as _t
    now = str(int(_t.time()))
    sign = hashlib.sha1(f"{key}{now}{secret}".encode()).hexdigest()
    try:
        r = requests.post(GOPLUS_TOKEN, json={"app_key": key, "time": now, "sign": sign},
                          timeout=TIMEOUT)
        r.raise_for_status()
        tok = (r.json().get("result") or {}).get("access_token")
    except (requests.RequestException, ValueError):
        tok = None
    if not tok:
        return {}
    _goplus_token_cache["token"] = tok
    return {"Authorization": f"Bearer {tok}"}


def _flag(v) -> int | None:
    """GoPlus flags are '0'/'1' strings. Missing or empty means unknown."""
    if v is None or v == "":
        return None
    return 1 if str(v).strip() in ("1", "true", "True") else 0


def _pct(v) -> float | None:
    """GoPlus taxes are fractions ('0.05' = 5%). Missing means unknown."""
    if v is None or v == "":
        return None
    return float(v) * 100


def _lp_locked(entries) -> float | None:
    if not entries:
        return None
    total = sum(float(h.get("percent") or 0) for h in entries)
    locked = sum(float(h.get("percent") or 0) for h in entries if str(h.get("is_locked")) == "1")
    return locked * 100 if total > 0 else None


def parse_goplus_evm(entry: dict) -> dict:
    return {
        "is_honeypot": _flag(entry.get("is_honeypot")),
        "buy_tax_pct": _pct(entry.get("buy_tax")),
        "sell_tax_pct": _pct(entry.get("sell_tax")),
        "is_mintable": _flag(entry.get("is_mintable")),
        "is_proxy": _flag(entry.get("is_proxy")),
        "lp_locked_pct": _lp_locked(entry.get("lp_holders")),
    }


def parse_goplus_solana(entry: dict) -> dict:
    mint = entry.get("mintable") or {}
    return {
        "is_honeypot": None,      # not reported for Solana tokens
        "buy_tax_pct": None,
        "sell_tax_pct": None,
        "is_mintable": _flag(mint.get("status")) if isinstance(mint, dict) else None,
        "is_proxy": None,
        "lp_locked_pct": _lp_locked(entry.get("lp_holders")),
    }


def goplus_security(token: str, chain: str, timeout: int = TIMEOUT) -> dict | None:
    """Parsed GoPlus record for the token, or None if GoPlus has no entry for it."""
    entry = goplus_entry(token, chain, timeout)
    if not entry:
        return None
    return parse_goplus_solana(entry) if chain == "sol" else parse_goplus_evm(entry)


def goplus_entry(token: str, chain: str, timeout: int = TIMEOUT) -> dict | None:
    """The raw GoPlus record for the token, or None if GoPlus has no entry for it."""
    headers = _goplus_auth_header()
    if chain == "sol":
        url = GOPLUS_SOL.format(token=token)
    elif chain in GOPLUS_CHAIN_ID:
        url = GOPLUS_EVM.format(chain_id=GOPLUS_CHAIN_ID[chain], token=token)
    else:
        raise ValueError(f"GoPlus does not cover chain {chain}")
    r = send_with_retry(lambda: requests.get(url, headers=headers, timeout=timeout))
    r.raise_for_status()
    body = r.json()
    if str(body.get("code")) == "4029":  # GoPlus rate-limit code, sent in the JSON body
        raise RateLimited(f"goplus {body.get('code')}: {body.get('message')}")
    if str(body.get("code")) != "1":
        raise RuntimeError(f"goplus error {body.get('code')}: {body.get('message')}")
    result = body.get("result") or {}
    return next(iter(result.values()), None) if result else None


def passes_safe(rec: dict, max_sell_tax: float = SAFE_MAX_SELL_TAX) -> tuple[bool, str]:
    """--safe-only rule: reject honeypots and sell tax above max_sell_tax percent.

    Unknown values do not cause rejection; only confirmed flags do.
    """
    if rec.get("is_honeypot") == 1:
        return False, "GoPlus flags honeypot"
    sell = rec.get("sell_tax_pct")
    if sell is not None and sell > max_sell_tax:
        return False, f"sell tax {sell:.1f}% > {max_sell_tax:g}%"
    return True, "ok"


# --- EVM contract audits during discovery and the custom watchlist -------------------------
import re as _re  # noqa: E402  (kept local to this section)

from . import db as _db  # noqa: E402
from . import contract_auditor as _ca  # noqa: E402
from . import flow_sustainability as _fs  # noqa: E402
from . import onchain as _oc  # noqa: E402

EVM_CHAINS = ("eth", "base", "bsc")
AUDIT_LIMIT = 5                      # verified EVM contracts audited per run
AUDIT_PAUSE_SECONDS = 0.3            # Etherscan free tier allows a few calls per second
WATCHLIST_PATH = Path(__file__).resolve().parents[1] / "data" / "audit_watchlist.json"
_ADDRESS_RE = _re.compile(r"0x[0-9a-fA-F]{40}")


def load_watchlist(path: Path | str = WATCHLIST_PATH) -> tuple[list[tuple[str, str]], str | None]:
    """Custom contracts from a JSON list of {"address": "0x...", "chain": "bsc"}.

    Returns (entries, note). A missing file is not an error: returns ([], None).
    Invalid entries are dropped and counted in the note, without printing addresses.
    """
    path = Path(path)
    if not path.is_file():
        return [], None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [], "watchlist unreadable (not valid JSON)"
    if not isinstance(data, list):
        return [], "watchlist must be a JSON list"
    out, dropped = [], 0
    for e in data:
        chain = e.get("chain") if isinstance(e, dict) else None
        addr = e.get("address") if isinstance(e, dict) else None
        if chain in _ca.CHAINS and isinstance(addr, str) and _ADDRESS_RE.fullmatch(addr):
            out.append((chain, addr))
        else:
            dropped += 1
    note = f"{dropped} invalid watchlist entr{'y' if dropped == 1 else 'ies'} skipped" if dropped else None
    return out, note


def safe_reason(exc: BaseException) -> str:
    """One-line reason for a log. The API key value is redacted if it appears in the message."""
    msg = str(exc).replace("\n", " ")
    key = os.environ.get("ETHERSCAN_API_KEY")
    if key:
        msg = msg.replace(key, "***")
    msg = msg[:160]
    return f"{type(exc).__name__}: {msg}" if msg else type(exc).__name__


def audit_evm_candidates(candidates: list[tuple[str, str]], audit_fn,
                         limit: int = AUDIT_LIMIT, sleeper=time.sleep,
                         required: list[tuple[str, str]] | None = None) -> dict:
    """Audit EVM contracts.

    `required` (qualifying pools without a saved audit) is always audited and does not count
    toward the limit. `candidates` are audited until `limit` verified contracts are saved.
    Unverified or failing contracts are reported in `warnings` as (chain, address, reason).
    """
    audited, skipped, warnings = [], Counter(), []
    seen = set()

    def audit_one(chain: str, addr: str) -> bool:
        try:
            rep = audit_fn(addr, chain)
        except Exception as e:  # one failing contract must not stop the scan
            skipped[type(e).__name__] += 1
            warnings.append((chain, addr, safe_reason(e)))
            return False
        if not rep.get("is_verified"):
            skipped["unverified"] += 1
            warnings.append((chain, addr, "source not verified on the explorer"))
            return False
        audited.append(rep)
        sleeper(AUDIT_PAUSE_SECONDS)
        return True

    for chain, addr in required or []:
        if chain not in EVM_CHAINS or (chain, addr.lower()) in seen:
            continue
        seen.add((chain, addr.lower()))
        audit_one(chain, addr)

    count = 0
    for chain, addr in candidates:
        if chain not in EVM_CHAINS or (chain, addr.lower()) in seen:
            continue
        seen.add((chain, addr.lower()))
        if count >= limit:
            break
        if audit_one(chain, addr):
            count += 1
    return {"audited": audited, "skipped": dict(skipped), "warnings": warnings}


def watch_flow(conn, chain: str, addr: str, days: float = 7, fetch_logs=None, price_fn=None) -> dict:
    """Deposit/withdraw flow check for one contract. Skips cleanly when no price is available,
    because USD amounts need one."""
    fetch_logs = fetch_logs or _ca.fetch_logs
    price_fn = price_fn or fetch_price_usd
    price = price_fn(addr, chain)
    if not price:
        return {"status": "skipped: no USD price for this contract"}
    raw, used = fetch_logs(addr, chain, days=days, topics=("Deposit", "Withdrawal"))
    decoded = _ca.decode_logs(raw)
    events = _fs.events_from_logs(decoded, price_usd=price, decimals=18, mode="contract")
    if events.empty:
        return {"status": f"no deposit or withdrawal events ({used})"}
    res = _fs.analyse_events(events)
    daily = res.pop("daily")
    rows = daily.reset_index().rename(columns={"index": "date"}).assign(
        date=lambda d: d["date"].dt.strftime("%Y-%m-%d")).to_dict("records")
    _db.save_flows(conn, addr, [
        {"date": r["date"], "daily_inflow": r["daily_inflow"], "daily_outflow": r["daily_outflow"],
         "net_flow": r["net_flow"], "cumulative_net": r["cumulative_net"],
         "outflow_inflow_ratio": None if r["outflow_inflow_ratio"] != r["outflow_inflow_ratio"]
         else r["outflow_inflow_ratio"]} for r in rows])
    return {"status": f"ok ({len(rows)} days, {used})", "alerts": len(res["alerts"])}


def existing_audit_keys(conn) -> set[tuple[str, str]]:
    return {(r[0].lower(), r[1]) for r in conn.execute("SELECT address, chain FROM contract_audits")}


def run_evm_audits(conn, res: dict, audit_fn=None, flow_fn=None, watchlist_path=WATCHLIST_PATH,
                   sleeper=time.sleep, refresh_fn=None) -> dict:
    """EVM audits for a discover run, then the custom watchlist (audit + flow check).

    1. Qualifying EVM pools with no saved audit are always audited.
    2. Up to AUDIT_LIMIT verified EVM candidates from the rest of the scan are audited.
    3. Watchlist contracts are audited and flow-checked.
    Warnings are plain one-line strings. They never include secret values.
    """
    summary = {"discovery": {}, "watchlist": {}, "notes": [], "warnings": []}
    injected = audit_fn is not None
    if audit_fn is None:
        if not os.environ.get("ETHERSCAN_API_KEY"):
            summary["notes"].append("ETHERSCAN_API_KEY not set; EVM audits skipped")
            return summary
        audit_fn = lambda a, c: _oc.with_onchain(_ca.audit_contract(address=a, chain=c))  # noqa: E731
    flow_fn = flow_fn or (lambda c, a: watch_flow(conn, c, a))

    existing = existing_audit_keys(conn)
    qualifying = [(r["chain"], r["token_address"]) for r in res.get("qualified", [])
                  if r["chain"] in EVM_CHAINS]
    others = [(r["chain"], r["token_address"]) for r in res.get("rejected", [])
              if r["chain"] in EVM_CHAINS]
    required = [c for c in qualifying if (c[1].lower(), c[0]) not in existing]
    out = audit_evm_candidates(others, audit_fn, sleeper=sleeper, required=required)
    for rep in out["audited"]:
        _db.save_audit(conn, rep)
    summary["discovery"] = {"audited": len(out["audited"]), "skipped": out["skipped"],
                            "queued_qualifying": len(required)}
    summary["warnings"] += [f"skipped {chain} {addr}: {reason}" for chain, addr, reason in out["warnings"]]

    entries, note = load_watchlist(watchlist_path)
    if note:
        summary["notes"].append(note)
    watch = {"audited": 0, "flows": {}, "skipped": {}}
    for chain, addr in entries:
        try:
            rep = audit_fn(addr, chain)
        except Exception as e:
            watch["skipped"][type(e).__name__] = watch["skipped"].get(type(e).__name__, 0) + 1
            summary["warnings"].append(f"watchlist {chain} {addr}: {safe_reason(e)}")
            continue
        if not rep.get("is_verified"):
            summary["warnings"].append(f"watchlist {chain} {addr}: source not verified on the explorer")
        _db.save_audit(conn, rep)
        watch["audited"] += 1
        try:
            status = flow_fn(chain, addr)
        except Exception as e:
            status = {"status": f"skipped: {type(e).__name__}"}
        watch["flows"][f"{chain}:{addr}"] = status["status"]
    summary["watchlist"] = watch
    # 4. Older audits without on-chain context are re-audited (default audit function only,
    #    or an explicit refresh_fn), so injected test doubles never trigger extra audits.
    if refresh_fn is not None or not injected:
        summary["refreshed"] = refresh_audits_without_onchain(conn, refresh_fn or audit_fn,
                                                              sleeper=sleeper)
    return summary


REFRESH_LIMIT = 15  # older audits re-audited per run to add on-chain context


def refresh_audits_without_onchain(conn, audit_fn, limit: int = REFRESH_LIMIT,
                                   sleeper=time.sleep) -> int:
    """Re-audit the latest saved audits that predate on-chain context.

    A fresh audit also applies current scanner rules, so old scores do not go stale.
    Failures are skipped quietly; the old row stays until a later run succeeds.
    """
    rows = conn.execute(
        "SELECT a.address, a.chain FROM contract_audits a JOIN ("
        " SELECT address, chain, MAX(audited_at) AS mx FROM contract_audits GROUP BY address, chain"
        ") m ON a.address=m.address AND a.chain=m.chain AND a.audited_at=m.mx"
        " WHERE a.onchain_json IS NULL AND a.chain IN ('eth','base','bsc')"
        " ORDER BY a.risk_score DESC LIMIT ?", (limit,)).fetchall()
    done = 0
    for address, chain in rows:
        try:
            rep = audit_fn(address, chain)
        except Exception:  # noqa: BLE001 - one failure must not stop the run
            continue
        if rep.get("onchain") is None:
            continue
        rep["audited_at"] = max(int(rep.get("audited_at") or 0), _db.now())
        _db.save_audit(conn, {**rep, "address": address, "chain": chain})
        done += 1
        sleeper(AUDIT_PAUSE_SECONDS)
    return done
