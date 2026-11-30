"""Static security triage for EVM smart contracts.

Sources, in order:
  1. Explorer API (Etherscan v2 endpoint, chain selected by chainid) when ETHERSCAN_API_KEY is set.
  2. Local Solidity file (--file *.sol) or a JSON file holding {"SourceCode": ..., "ABI": ...}
     or a bare ABI list.

This is pattern-based triage, not a formal audit. Every finding is a heuristic match on source
text and must be confirmed by reading the code. See audit_rubric.md.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

import requests

CHAINS = {"eth": 1, "bsc": 56, "base": 8453}
ETHERSCAN_V2 = "https://api.etherscan.io/v2/api"
TIMEOUT = 30

# --- pattern catalogue -------------------------------------------------------
ADMIN_PATTERNS = {
    "mutable_fees": r"\b(setFee\w*|setTax\w*|setBuyTax|setSellTax|setTransferFee|updateFee\w*)\b",
    "pause_switch": r"\b(pause|unpause|enableTrading|setTradingEnabled|setPaused|tradingEnabled)\b",
    "address_restrictions": r"\b(isBlacklisted|blacklist\w*|setBot\w*|blockAddress\w*|setBlocked)\b",
    "transaction_limits": r"\b(maxTxAmount|setMaxTx\w*|maxWallet\w*|setMaxWallet\w*|transactionLimit\w*)\b",
    "upgradeable_proxy": r"\b(delegatecall|upgradeTo\w*|_implementation|UUPSUpgradeable|"
                         r"TransparentUpgradeableProxy)\b",
    "admin_vault_sweep": r"\b(emergencyWithdraw\w*|rescueTokens|rescueETH|withdrawStuck\w*|"
                         r"sweep\w*|recoverTokens|recoverETH)\b",
}
YIELD_EXTERNAL = re.compile(
    r"\b(IUniswap\w*|swapExact\w*|swapTokensFor\w*|addLiquidity\w*|IStaking\w*|stake\(|"
    r"ILendingPool\w*|aave|compound|borrow\(|supplyTo\w*)\b", re.IGNORECASE)
YIELD_INTERNAL_BALANCE = re.compile(r"address\s*\(\s*this\s*\)\s*\.\s*balance")
PAYOUT = re.compile(r"\.transfer\s*\(|\.call\s*\{\s*value|distribut\w*|dividend\w*", re.IGNORECASE)
FUNCTION_RE = re.compile(r"\bfunction\s+(\w+)\s*\(")
ONLY_OWNER_RE = re.compile(r"\bonly(Owner|Admin|Role)\b")
COMMENT_RE = re.compile(r"//[^\n]*|/\*.*?\*/", re.DOTALL)

WEIGHTS = {"mutable_fees": 15, "pause_switch": 12, "address_restrictions": 15,
           "transaction_limits": 8, "upgradeable_proxy": 20, "admin_vault_sweep": 20}


def strip_comments(src: str) -> str:
    return COMMENT_RE.sub("", src)


def classify_yield(src: str) -> str:
    external = bool(YIELD_EXTERNAL.search(src))
    internal = bool(YIELD_INTERNAL_BALANCE.search(src)) and bool(PAYOUT.search(src))
    if internal and external:
        return "mixed_external_and_internal_balance_payout"
    if internal:
        return "unbacked_internal_balance_payout"
    if external:
        return "external_protocol_routing"
    return "none_detected"


def find_admin_privileges(src: str, abi_names: list[str] | None = None) -> dict:
    fns = set(FUNCTION_RE.findall(src)) | set(abi_names or [])
    found = {}
    for cat, pat in ADMIN_PATTERNS.items():
        hits = sorted({m for m in re.findall(pat, src)} | {f for f in fns if re.search(pat, f)})
        if hits:
            found[cat] = hits
    owner_gated = len(ONLY_OWNER_RE.findall(src))
    if owner_gated:
        found["owner_gated_functions"] = owner_gated
    return found


def risk_score(yield_mech: str, privileges: dict, is_verified: bool | None) -> float:
    score = 0.0
    if yield_mech == "unbacked_internal_balance_payout":
        score += 30
    elif yield_mech == "mixed_external_and_internal_balance_payout":
        score += 15
    elif yield_mech == "external_protocol_routing":
        score += 5
    for cat, w in WEIGHTS.items():
        if cat in privileges:
            score += w
    if privileges.get("owner_gated_functions", 0) > 10:
        score += 5
    if is_verified is False:
        score += 10
    return float(min(score, 100))


def analyse_source(src: str, abi_names: list[str] | None = None, is_verified: bool | None = None,
                   name: str | None = None, address: str | None = None,
                   chain: str | None = None) -> dict:
    clean = strip_comments(src)
    yield_mech = classify_yield(clean)
    privs = find_admin_privileges(clean, abi_names)
    return {
        "address": address, "chain": chain, "name": name, "is_verified": is_verified,
        "yield_mechanism": yield_mech, "admin_privileges": privs,
        "risk_score": risk_score(yield_mech, privs, is_verified),
        "functions": sorted(set(FUNCTION_RE.findall(clean))),
        "audited_at": int(time.time()),
    }


# --- sources -----------------------------------------------------------------
def fetch_explorer(address: str, chain: str, api_key: str | None = None) -> dict:
    api_key = api_key or os.environ.get("ETHERSCAN_API_KEY")
    if not api_key:
        raise RuntimeError("ETHERSCAN_API_KEY is not set; use --file for a local source")
    if chain not in CHAINS:
        raise ValueError(f"unsupported chain {chain}; choose from {sorted(CHAINS)}")
    params = {"chainid": CHAINS[chain], "module": "contract", "action": "getsourcecode",
              "address": address, "apikey": api_key}
    r = requests.get(ETHERSCAN_V2, params=params, timeout=TIMEOUT)
    r.raise_for_status()
    body = r.json()
    if body.get("status") != "1" or not body.get("result"):
        raise RuntimeError(f"explorer error: {body.get('message')} {body.get('result')}")
    row = body["result"][0]
    src = row.get("SourceCode") or ""
    if src.startswith("{{"):  # multi-file standard JSON input
        src = "\n".join(v.get("content", "") for v in json.loads(src[1:-1])["sources"].values())
    return {"source": src, "name": row.get("ContractName"),
            "is_verified": bool(src), "abi": row.get("ABI")}


def load_local(path: str | Path) -> dict:
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="ignore")
    if p.suffix == ".json":
        data = json.loads(text)
        if isinstance(data, list):
            return {"source": "", "name": p.stem, "is_verified": None, "abi": data}
        return {"source": data.get("SourceCode", ""), "name": data.get("ContractName", p.stem),
                "is_verified": None, "abi": data.get("ABI")}
    return {"source": text, "name": p.stem, "is_verified": False, "abi": None}


def abi_function_names(abi) -> list[str]:
    if not abi:
        return []
    if isinstance(abi, str):
        try:
            abi = json.loads(abi)
        except json.JSONDecodeError:
            return []
    return [item["name"] for item in abi if item.get("type") == "function" and "name" in item]


def audit_contract(address: str | None = None, chain: str | None = None,
                   file: str | None = None, api_key: str | None = None) -> dict:
    if file:
        src = load_local(file)
        source_note = f"local file {file}"
    else:
        if not address or not chain:
            raise ValueError("provide --address and --chain, or --file")
        src = fetch_explorer(address, chain, api_key)
        source_note = "explorer"
    rep = analyse_source(src["source"], abi_function_names(src.get("abi")),
                         is_verified=src.get("is_verified"), name=src.get("name"),
                         address=address or file, chain=chain or "local")
    rep["source"] = source_note
    return rep


def fetch_event_logs(address: str, chain: str, from_block: int, to_block: int,
                     api_key: str | None = None) -> list[dict]:
    """Raw logs for an address (Deposit/Withdraw are decoded by the caller via topic0)."""
    api_key = api_key or os.environ.get("ETHERSCAN_API_KEY")
    if not api_key:
        raise RuntimeError("ETHERSCAN_API_KEY is not set")
    params = {"chainid": CHAINS[chain], "module": "logs", "action": "getLogs",
              "address": address, "fromBlock": from_block, "toBlock": to_block,
              "page": 1, "offset": 1000, "apikey": api_key}
    r = requests.get(ETHERSCAN_V2, params=params, timeout=TIMEOUT)
    r.raise_for_status()
    body = r.json()
    if body.get("status") != "1":
        raise RuntimeError(f"explorer error: {body.get('message')} {body.get('result')}")
    return body["result"]
