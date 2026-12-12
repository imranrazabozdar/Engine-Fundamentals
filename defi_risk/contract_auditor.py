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

WEIGHTS = {"mutable_fees": 15, "pause_switch": 15, "address_restrictions": 15,
           "transaction_limits": 8, "upgradeable_proxy": 20, "admin_vault_sweep": 20}


def strip_comments(src: str) -> str:
    return COMMENT_RE.sub("", src)


INTERFACE_RE = re.compile(r"\binterface\s+\w+[^{;]*\{")


def strip_interfaces(src: str) -> str:
    """Remove `interface X { ... }` blocks.

    An interface only declares the functions of some other contract. Nothing in it runs on this
    contract, so a name like emergencyWithdraw inside an interface is not an admin control here.
    """
    out, pos = [], 0
    for m in INTERFACE_RE.finditer(src):
        if m.start() < pos:
            continue  # nested inside a block already removed
        depth, i = 1, m.end()
        while i < len(src) and depth:
            depth += {"{": 1, "}": -1}.get(src[i], 0)
            i += 1
        out.append(src[pos:m.start()])
        pos = i
    out.append(src[pos:])
    return "".join(out)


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


FUNCTION_BODY_RE = re.compile(r"\bfunction\s+(\w+)\s*\(([^)]*)\)([^{;]*)\{([^{}]*)\}")
FEE_SETTER_RE = re.compile(r"^(setFee|setTax|setBuyTax|setSellTax|setTransferFee|updateFee)")
# A fee setter is bounded when a require/revert check compares its input against a cap:
# a numeric literal or a MAX/CAP/LIMIT identifier.
BOUND_CHECK_RE = re.compile(
    r"(require\s*\(|if\s*\()[^;)]*?(<=|<|>=|>)\s*(\d[\d_]*|\w*(?:MAX|CAP|LIMIT)\w*)", re.IGNORECASE)


def bounded_fee_setters(src: str) -> tuple[list[str], list[str]]:
    """Return (bounded, unbounded) fee-setter names. Bounded means the body enforces a cap."""
    bounded, unbounded = [], []
    for m in FUNCTION_BODY_RE.finditer(src):
        name, body = m.group(1), m.group(4)
        if not FEE_SETTER_RE.match(name):
            continue
        (bounded if BOUND_CHECK_RE.search(body) else unbounded).append(name)
    return sorted(set(bounded)), sorted(set(unbounded))


def find_admin_privileges(src: str, abi_names: list[str] | None = None) -> dict:
    fns = set(FUNCTION_RE.findall(src)) | set(abi_names or [])
    found = {}
    for cat, pat in ADMIN_PATTERNS.items():
        hits = sorted({m for m in re.findall(pat, src)} | {f for f in fns if re.search(pat, f)})
        if hits:
            found[cat] = hits
    # Fee controls: only unbounded setters count as an unrestricted fee trap.
    bounded, unbounded = bounded_fee_setters(src)
    if "mutable_fees" in found:
        fee_hits = [f for f in found["mutable_fees"] if f in unbounded or f not in bounded]
        if fee_hits:
            found["mutable_fees"] = sorted(fee_hits)
        else:
            del found["mutable_fees"]
    if bounded:
        found["bounded_fee_setters"] = bounded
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
    clean = strip_interfaces(strip_comments(src))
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


# --- Keccak-256 and EVM log decoding ------------------------------------------
# Pure-Python Keccak-256 (the pre-NIST variant used by Ethereum, not SHA3-256).
_MASK = (1 << 64) - 1
_RC = [0x0000000000000001, 0x0000000000008082, 0x800000000000808A, 0x8000000080008000,
       0x000000000000808B, 0x0000000080000001, 0x8000000080008081, 0x8000000000008009,
       0x000000000000008A, 0x0000000000000088, 0x0000000080008009, 0x000000008000000A,
       0x000000008000808B, 0x800000000000008B, 0x8000000000008089, 0x8000000000008003,
       0x8000000000008002, 0x8000000000000080, 0x000000000000800A, 0x800000008000000A,
       0x8000000080008081, 0x8000000000008080, 0x0000000080000001, 0x8000000080008008]
# _ROT[x][y]: rotation offsets (rho step)
_ROT = [[0, 36, 3, 41, 18], [1, 44, 10, 45, 2], [62, 6, 43, 15, 61],
        [28, 55, 25, 21, 56], [27, 20, 39, 8, 14]]


def _rotl(v: int, n: int) -> int:
    n %= 64
    return v if n == 0 else ((v << n) | (v >> (64 - n))) & _MASK


def _keccak_f(A):
    for rnd in range(24):
        C = [A[x][0] ^ A[x][1] ^ A[x][2] ^ A[x][3] ^ A[x][4] for x in range(5)]
        D = [C[(x - 1) % 5] ^ _rotl(C[(x + 1) % 5], 1) for x in range(5)]
        A = [[A[x][y] ^ D[x] for y in range(5)] for x in range(5)]
        B = [[0] * 5 for _ in range(5)]
        for x in range(5):
            for y in range(5):
                B[y][(2 * x + 3 * y) % 5] = _rotl(A[x][y], _ROT[x][y])
        A = [[B[x][y] ^ ((~B[(x + 1) % 5][y] & _MASK) & B[(x + 2) % 5][y])
              for y in range(5)] for x in range(5)]
        A[0][0] ^= _RC[rnd]
    return A


def keccak256(data: bytes) -> bytes:
    rate = 136
    msg = bytearray(data) + b"\x01"
    while len(msg) % rate:
        msg.append(0)
    msg[-1] |= 0x80
    A = [[0] * 5 for _ in range(5)]
    for off in range(0, len(msg), rate):
        block = msg[off:off + rate]
        for i in range(rate // 8):
            A[i % 5][i // 5] ^= int.from_bytes(block[8 * i:8 * i + 8], "little")
        A = _keccak_f(A)
    out = b""
    for i in range(4):
        out += A[i % 5][i // 5].to_bytes(8, "little")
    return out


def event_topic(signature: str) -> str:
    return "0x" + keccak256(signature.encode()).hex()


TRANSFER_TOPIC = event_topic("Transfer(address,address,uint256)")
DEPOSIT_TOPIC = event_topic("Deposit(address,uint256)")        # WETH-style: dst indexed
WITHDRAWAL_TOPIC = event_topic("Withdrawal(address,uint256)")  # WETH-style: src indexed
EVENT_TOPICS = {"Transfer": TRANSFER_TOPIC, "Deposit": DEPOSIT_TOPIC,
                "Withdrawal": WITHDRAWAL_TOPIC}
BLOCKS_PER_DAY = {"eth": 7200, "bsc": 28800, "base": 43200}


def _hex_int(x) -> int:
    if isinstance(x, int):
        return x
    return int(x, 16) if isinstance(x, str) and x.startswith("0x") else int(x)


def topic_address(topic: str) -> str:
    """Address from a 32-byte indexed topic (last 20 bytes)."""
    t = topic[2:] if topic.startswith("0x") else topic
    if len(t) != 64:
        raise ValueError("indexed address topic must be 32 bytes")
    return "0x" + t[-40:].lower()


def decode_log(log: dict) -> dict | None:
    """Decode one explorer log into {kind, src, dst, amount_raw, timestamp, block, tx}.

    Standard layouts (32-byte words):
      Transfer(address indexed from, address indexed to, uint256 value)
      Deposit(address indexed dst, uint256 wad)
      Withdrawal(address indexed src, uint256 wad)
    Returns None for logs that are not one of these events.
    """
    topics = log.get("topics") or []
    if not topics:
        return None
    t0 = topics[0].lower()
    data = log.get("data", "0x")
    data = data[2:] if data.startswith("0x") else data
    if len(data) < 64:
        return None
    amount = int(data[:64], 16)
    ts = _hex_int(log.get("timeStamp", log.get("timestamp", 0)))
    base = {"amount_raw": amount, "timestamp": ts,
            "block": _hex_int(log.get("blockNumber", 0)), "tx": log.get("transactionHash")}
    if t0 == TRANSFER_TOPIC and len(topics) >= 3:
        return {"kind": "Transfer", "src": topic_address(topics[1]),
                "dst": topic_address(topics[2]), **base}
    if t0 == DEPOSIT_TOPIC and len(topics) >= 2:
        return {"kind": "Deposit", "src": None, "dst": topic_address(topics[1]), **base}
    if t0 == WITHDRAWAL_TOPIC and len(topics) >= 2:
        return {"kind": "Withdrawal", "src": topic_address(topics[1]), "dst": None, **base}
    return None


def decode_logs(logs: list[dict]) -> list[dict]:
    return [d for d in (decode_log(lg) for lg in logs) if d is not None]


def fetch_latest_block(chain: str, api_key: str | None = None) -> int:
    api_key = api_key or os.environ.get("ETHERSCAN_API_KEY")
    if not api_key:
        raise RuntimeError("ETHERSCAN_API_KEY is not set")
    r = requests.get(ETHERSCAN_V2, params={"chainid": CHAINS[chain], "module": "proxy",
                                           "action": "eth_blockNumber", "apikey": api_key},
                     timeout=TIMEOUT)
    r.raise_for_status()
    return int(r.json()["result"], 16)


class PlanRestricted(RuntimeError):
    """Explorer refused the request because the API key's plan does not allow it."""


def fetch_decoded_logs(address: str, chain: str, days: float = 30, topics=("Deposit", "Withdrawal"),
                       api_key: str | None = None, chunk_blocks: int = 43200 * 1,
                       max_pages: int = 20) -> list[dict]:
    """Paginated explorer getLogs over the last `days`, decoded to standard event records.

    Queries one topic0 at a time in chunks of `chunk_blocks` blocks to stay under explorer
    result limits. Transfer decoding needs no extra filter; pass topics=("Transfer",).
    """
    api_key = api_key or os.environ.get("ETHERSCAN_API_KEY")
    if not api_key:
        raise RuntimeError("ETHERSCAN_API_KEY is not set; event logs need an explorer key")
    if chain not in CHAINS:
        raise ValueError(f"unsupported chain {chain}")
    latest = fetch_latest_block(chain, api_key)
    start = max(0, latest - int(days * BLOCKS_PER_DAY[chain]))
    out: list[dict] = []
    for topic_name in topics:
        topic0 = EVENT_TOPICS[topic_name]
        lo = start
        while lo <= latest:
            hi = min(latest, lo + chunk_blocks - 1)
            for page in range(1, max_pages + 1):
                params = {"chainid": CHAINS[chain], "module": "logs", "action": "getLogs",
                          "address": address, "fromBlock": lo, "toBlock": hi,
                          "topic0": topic0, "page": page, "offset": 1000, "apikey": api_key}
                r = requests.get(ETHERSCAN_V2, params=params, timeout=TIMEOUT)
                r.raise_for_status()
                body = r.json()
                if body.get("status") != "1":
                    msg = str(body.get("message", "")) + str(body.get("result", ""))
                    if "No records found" in msg:
                        break
                    if is_plan_restriction(msg):
                        raise PlanRestricted(msg)
                    raise RuntimeError(f"explorer error: {msg}")
                rows = body["result"]
                out.extend(rows)
                time.sleep(0.25)  # respect explorer rate limits
                if len(rows) < 1000:
                    break
            lo = hi + 1
    return out


# --- JSON-RPC log fallback (free-tier explorer restrictions) -------------------------
PUBLIC_RPC = {
    "eth": "https://ethereum-rpc.publicnode.com",
    "base": "https://base-rpc.publicnode.com",
    "bsc": "https://bsc-rpc.publicnode.com",
}
RPC_ENV = {"eth": "ETH_RPC_URL", "base": "BASE_RPC_URL", "bsc": "BSC_RPC_URL"}
RESTRICTION_HINTS = ("upgrade", "free", "not supported", "pro plan", "restricted",
                     "not available", "max rate", "deprecated")
RPC_CHUNK_BLOCKS = 2000
RPC_MIN_CHUNK = 50


def rpc_url_for(chain: str, override: str | None = None) -> str:
    """--rpc-url wins, then <CHAIN>_RPC_URL from the environment, then the public endpoint."""
    if override:
        return override
    return os.environ.get(RPC_ENV[chain]) or PUBLIC_RPC[chain]


def is_plan_restriction(message: str) -> bool:
    m = (message or "").lower()
    return any(h in m for h in RESTRICTION_HINTS)


def rpc_call(url: str, method: str, params: list):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    r = requests.post(url, json=body, timeout=TIMEOUT)
    r.raise_for_status()
    out = r.json()
    if "error" in out:
        raise RuntimeError(f"rpc {method}: {out['error']}")
    return out["result"]


def rpc_batch(url: str, requests_list: list[tuple[str, list]]) -> list:
    """One HTTP call carrying many JSON-RPC requests. Returns results in request order."""
    body = [{"jsonrpc": "2.0", "id": i, "method": m, "params": p}
            for i, (m, p) in enumerate(requests_list)]
    r = requests.post(url, json=body, timeout=TIMEOUT)
    r.raise_for_status()
    out = r.json()
    by_id = {item["id"]: item for item in out}
    results = []
    for i in range(len(requests_list)):
        item = by_id.get(i)
        if item is None or "error" in item:
            raise RuntimeError(f"rpc batch item {i}: {(item or {}).get('error')}")
        results.append(item["result"])
    return results


def block_ranges(start: int, end: int, chunk: int) -> list[tuple[int, int]]:
    """Contiguous, non-overlapping inclusive [lo, hi] ranges covering start..end."""
    if chunk < 1:
        raise ValueError("chunk must be >= 1")
    out, lo = [], start
    while lo <= end:
        hi = min(end, lo + chunk - 1)
        out.append((lo, hi))
        lo = hi + 1
    return out


RPC_BATCH_SIZE = 100


def fetch_logs_rpc(address: str, chain: str, days: float = 30, topics=("Deposit", "Withdrawal"),
                   rpc_url: str | None = None, chunk_blocks: int = RPC_CHUNK_BLOCKS,
                   call=rpc_call, batch=rpc_batch) -> list[dict]:
    """eth_getLogs over the last `days`, in chunked block ranges.

    Chunks are halved on 'range too large' / 'limit' style errors and retried. Each log gets
    'timeStamp' from its block (cached per block), so decode_log works unchanged.
    `call` is injectable for tests.
    """
    url = rpc_url_for(chain, rpc_url)
    latest = int(call(url, "eth_blockNumber", []), 16)
    start = max(0, latest - int(days * BLOCKS_PER_DAY[chain]))
    ranges = block_ranges(start, latest, chunk_blocks)
    logs: list[dict] = []
    block_ts: dict[int, int] = {}
    for topic_name in topics:
        topic0 = EVENT_TOPICS[topic_name]
        pending = list(ranges)
        while pending:
            lo, hi = pending.pop(0)
            try:
                got = call(url, "eth_getLogs", [{
                    "address": address, "topics": [topic0],
                    "fromBlock": hex(lo), "toBlock": hex(hi)}])
            except RuntimeError as e:
                msg = str(e).lower()
                size = hi - lo + 1
                if ("range" in msg or "limit" in msg or "too" in msg or "exceed" in msg) \
                        and size > RPC_MIN_CHUNK:
                    mid = lo + size // 2
                    pending[0:0] = [(lo, mid - 1), (mid, hi)]
                    continue
                raise
            logs.extend(got)
    needed = sorted({int(lg["blockNumber"], 16) for lg in logs})
    if needed:
        if batch is None:
            for bn in needed:
                blk = call(url, "eth_getBlockByNumber", [hex(bn), False])
                block_ts[bn] = int(blk["timestamp"], 16)
        else:
            for i in range(0, len(needed), RPC_BATCH_SIZE):
                part = needed[i:i + RPC_BATCH_SIZE]
                blocks = batch(url, [("eth_getBlockByNumber", [hex(bn), False]) for bn in part])
                for bn, blk in zip(part, blocks):
                    block_ts[bn] = int(blk["timestamp"], 16)
    for lg in logs:
        lg["timeStamp"] = hex(block_ts[int(lg["blockNumber"], 16)])
    return logs


def fetch_logs(address: str, chain: str, days: float = 30, topics=("Deposit", "Withdrawal"),
               api_key: str | None = None, rpc_url: str | None = None, source: str = "auto",
               call=rpc_call) -> tuple[list[dict], str]:
    """Logs from the explorer or JSON-RPC. Returns (raw_logs, source_used).

    source="auto": explorer first; on a plan restriction or missing key, use JSON-RPC.
    source="rpc" (or --rpc-url given): JSON-RPC only.
    source="explorer": explorer only, errors are raised.
    """
    if rpc_url:
        source = "rpc"
    if source == "rpc":
        return fetch_logs_rpc(address, chain, days, topics, rpc_url, call=call), "rpc"
    key = api_key or os.environ.get("ETHERSCAN_API_KEY")
    if not key:
        if source == "explorer":
            raise RuntimeError("ETHERSCAN_API_KEY is not set")
        return fetch_logs_rpc(address, chain, days, topics, None, call=call), "rpc (no key)"
    try:
        return fetch_decoded_logs(address, chain, days, topics, key), "explorer"
    except PlanRestricted:
        if source == "explorer":
            raise
        return fetch_logs_rpc(address, chain, days, topics, None, call=call), "rpc (plan restricted)"
