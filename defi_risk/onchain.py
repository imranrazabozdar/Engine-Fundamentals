"""On-chain context for a static contract audit.

Static source scanning sees what admin functions exist. It cannot see who may call them today
or whether the deployed contract can be upgraded. This module reads that from the chain:

  * owner()                - renounced (zero or dead address), externally owned, or a contract
  * EIP-1167 minimal clone - logic fixed in bytecode, so the contract can never be upgraded
  * EIP-1967 slots         - implementation, admin and beacon of a standard upgradeable proxy

The raw static score from contract_auditor is never changed. `adjusted_risk_score` is a separate
number that discounts only controls the chain shows nobody can use. Anything the chain cannot
confirm, including a failed lookup, leaves the score as it is.
"""
from __future__ import annotations

from . import contract_auditor as _ca

OWNER_SELECTOR = "0x8da5cb5b"  # owner()
SLOT_IMPLEMENTATION = "0x360894a13ba1a3210667c828492db98dca3e2076cc3735a920a3ca505d382bbc"
SLOT_ADMIN = "0xb53127684a568b3173ae13b9f8a6016e243e63b6e8ee1178d6a717850b5d6103"
SLOT_BEACON = "0xa3f0ad74e5423aebfd80d3ef4346578335a9a72aeaee59ff6cb3582b35133d50"
CLONE_PREFIX = "363d3d373d3d3d363d73"  # EIP-1167 runtime code, followed by the 20-byte target
ZERO = "0x" + "0" * 40
DEAD_ADDRESSES = {ZERO, "0x000000000000000000000000000000000000dead"}

# Controls that only the owner can use in the contracts we scan. Discounted when ownership is
# renounced and no role-based access control or proxy admin remains.
OWNER_DEPENDENT = ("mutable_fees", "pause_switch", "address_restrictions",
                   "transaction_limits", "admin_vault_sweep")
ROLE_FUNCTIONS = {"grantRole", "revokeRole", "hasRole", "renounceRole", "_grantRole"}
UPGRADE_HITS = ("upgradeTo", "UUPSUpgradeable", "TransparentUpgradeableProxy", "_implementation")


def _word_to_address(word: str | None) -> str | None:
    if not word or word == "0x" or len(word) < 42:
        return None
    return ("0x" + word[-40:]).lower()


def clone_target(code: str | None) -> str | None:
    """Implementation address of an EIP-1167 minimal clone, else None."""
    code = (code or "").lower()
    i = code.find(CLONE_PREFIX)
    if i < 0:
        return None
    start = i + len(CLONE_PREFIX)
    target = code[start:start + 40]
    return "0x" + target if len(target) == 40 else None


def onchain_context(address: str, chain: str, rpc_url: str | None = None,
                    batch=None) -> dict:
    """Read owner, clone and proxy facts. Never raises: failures return status 'unknown'."""
    batch = batch or _ca.rpc_batch
    try:
        url = _ca.rpc_url_for(chain, rpc_url)
        code, owner_word, impl_w, admin_w, beacon_w = batch(url, [
            ("eth_getCode", [address, "latest"]),
            ("eth_call", [{"to": address, "data": OWNER_SELECTOR}, "latest"]),
            ("eth_getStorageAt", [address, SLOT_IMPLEMENTATION, "latest"]),
            ("eth_getStorageAt", [address, SLOT_ADMIN, "latest"]),
            ("eth_getStorageAt", [address, SLOT_BEACON, "latest"]),
        ])
    except Exception as e:  # noqa: BLE001 - any RPC failure means we know nothing new
        return {"status": "unknown", "error": type(e).__name__}

    def nonzero(word):
        a = _word_to_address(word)
        return a if a and a != ZERO else None

    owner = _word_to_address(owner_word)
    owner_type = None
    if owner is None:
        owner_status = "no_owner_function"
    elif owner in DEAD_ADDRESSES:
        owner_status = "renounced"
    else:
        try:
            owner_code = batch(url, [("eth_getCode", [owner, "latest"])])[0]
            owner_type = "contract" if owner_code and owner_code != "0x" else "eoa"
            owner_status = owner_type
        except Exception:  # noqa: BLE001
            owner_status = "unknown"
    target = clone_target(code)
    impl, admin, beacon = nonzero(impl_w), nonzero(admin_w), nonzero(beacon_w)
    return {
        "status": "ok",
        "owner": owner,
        "owner_status": owner_status,  # renounced | eoa | contract | no_owner_function | unknown
        "is_minimal_clone": target is not None,
        "clone_target": target,
        "proxy_implementation": impl,
        "proxy_admin": admin,
        "proxy_beacon": beacon,
        # True: a standard proxy that can change logic. False: a clone, which never can.
        # None: not determinable from standard slots (a custom proxy may exist).
        "upgradeable": False if target else (True if (impl or beacon) else None),
    }


def adjusted_risk_score(report: dict, ctx: dict | None) -> tuple[float, list[str]]:
    """The static score minus controls the chain shows are unusable, with the reasons.

    Discounts:
      * upgradeable_proxy, when the contract is an EIP-1167 clone, or when no proxy slot is set
        and the only proxy evidence was a bare delegatecall (common in library code)
      * owner-only controls and the many-owner-functions bonus, when owner() is renounced and no
        role-based access control or proxy admin remains
    """
    raw = float(report.get("risk_score") or 0)
    if not ctx or ctx.get("status") != "ok":
        return raw, []
    privs = report.get("admin_privileges") or {}
    functions = set(report.get("functions") or [])
    weights = _ca.WEIGHTS
    score, reasons = raw, []

    proxy_hits = privs.get("upgradeable_proxy") or []
    if proxy_hits:
        only_delegatecall = not any(h.startswith(UPGRADE_HITS) for h in proxy_hits)
        if ctx.get("is_minimal_clone"):
            score -= weights["upgradeable_proxy"]
            reasons.append("minimal clone: logic cannot be upgraded")
        elif ctx.get("upgradeable") is None and only_delegatecall:
            score -= weights["upgradeable_proxy"]
            reasons.append("no proxy slot set; delegatecall only in library code")

    renounced = (ctx.get("owner_status") == "renounced" and not ctx.get("proxy_admin")
                 and not (functions & ROLE_FUNCTIONS))
    if renounced:
        dropped = [c for c in OWNER_DEPENDENT if c in privs]
        for c in dropped:
            score -= weights[c]
        if privs.get("owner_gated_functions", 0) > 10:
            score -= 5
        if dropped:
            reasons.append("ownership renounced: " + ", ".join(dropped) + " cannot be used")
        else:
            reasons.append("ownership renounced")
    return float(max(0.0, min(100.0, score))), reasons


def with_onchain(report: dict, ctx_fn=onchain_context) -> dict:
    """Attach on-chain context and the adjusted score to an audit report (a new dict)."""
    address, chain = report.get("address"), report.get("chain")
    if not address or chain not in _ca.CHAINS:
        return {**report, "onchain": None, "adjusted_risk_score": report.get("risk_score"),
                "adjustment_reasons": []}
    ctx = ctx_fn(address, chain)
    score, reasons = adjusted_risk_score(report, ctx)
    return {**report, "onchain": ctx, "adjusted_risk_score": score, "adjustment_reasons": reasons}
