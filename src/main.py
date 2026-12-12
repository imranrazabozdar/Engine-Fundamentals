"""Apify Actor: static security triage for EVM smart contracts.

Wraps the existing ``defi_risk`` audit engine. The scoring rules live in
``defi_risk.contract_auditor`` and are not changed here; this module only
validates input, calls the engine, and maps its output to the flat dataset
schema in ``.actor/dataset_schema.json``.

Output is static triage for security review. It is not investment advice and
is not a guarantee that a contract is safe.
"""

from __future__ import annotations

import asyncio
import os
import re
import time

from apify import Actor

from defi_risk import contract_auditor, onchain

ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")
MAX_CONTRACTS = 25
# Used when a run starts with no contracts (API, schedule, or Apify's own test run).
DEFAULT_CONTRACTS = [{"chain": "eth", "address": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"}]
PACING_SECONDS = 0.25  # stay under the explorer's per-second limit
HIGH_RISK_ABOVE = 50   # matches the high-risk threshold used in the PDF report
MEDIUM_RISK_FROM = 15  # matches the benchmark contract threshold
ONCHAIN_FN = onchain.onchain_context  # replaced in tests so they make no network calls


def risk_level(score: float) -> str:
    if score > HIGH_RISK_ABOVE:
        return "high"
    if score >= MEDIUM_RISK_FROM:
        return "medium"
    return "low"


def flags_from(report: dict) -> list[str]:
    """Scored admin-control categories that were found, plus an unverified flag."""
    privs = report.get("admin_privileges", {})
    flags = [cat for cat in contract_auditor.WEIGHTS if cat in privs]
    if report.get("is_verified") is False:
        flags.append("unverified_source")
    return flags


def summarise(score: float, level: str, flags: list[str],
              adjusted: float | None = None, reasons: list[str] | None = None) -> str:
    listed = ", ".join(flags) if flags else "none"
    text = f"Static triage score {score:.0f}/100 ({level}). Flags: {listed}."
    if adjusted is not None and abs(adjusted - score) >= 0.5:
        text += (f" After on-chain checks: {adjusted:.0f}/100 ({risk_level(adjusted)}); "
                 + "; ".join(reasons or []) + ".")
    return text + " Not investment advice."


def to_record(report: dict, chain: str, address: str, include_raw: bool) -> dict:
    score = float(report["risk_score"])
    level = risk_level(score)
    flags = flags_from(report)
    privs = report.get("admin_privileges", {})
    ctx = report.get("onchain") or {}
    known = ctx.get("status") == "ok"
    adjusted = report.get("adjusted_risk_score")
    adjusted = score if adjusted is None else float(adjusted)
    reasons = report.get("adjustment_reasons") or []
    record = {
        "chain": chain,
        "address": address,
        "riskScore": score,
        "riskLevel": level,
        "flags": flags,
        "isUpgradeableProxy": "upgradeable_proxy" in privs,
        "hasAdminVaultSweep": "admin_vault_sweep" in privs,
        "summary": summarise(score, level, flags, adjusted, reasons),
        "auditedAt": report.get("audited_at") or int(time.time()),
        "error": None,
        "adjustedRiskScore": adjusted,
        "adjustedRiskLevel": risk_level(adjusted),
        "adjustmentReasons": reasons,
        "ownerStatus": ctx.get("owner_status") if known else "unknown",
        "isMinimalClone": ctx.get("is_minimal_clone") if known else None,
        "onchainUpgradeable": ctx.get("upgradeable") if known else None,
    }
    if include_raw:
        record["rawFindings"] = {
            "name": report.get("name"),
            "isVerified": report.get("is_verified"),
            "yieldMechanism": report.get("yield_mechanism"),
            "adminPrivileges": privs,
            "functions": report.get("functions", []),
        }
    return record


def error_record(chain: str, address: str, message: str) -> dict:
    return {
        "chain": chain, "address": address, "riskScore": None, "riskLevel": None,
        "flags": [], "isUpgradeableProxy": None, "hasAdminVaultSweep": None,
        "summary": None, "auditedAt": int(time.time()), "error": message,
        "adjustedRiskScore": None, "adjustedRiskLevel": None, "adjustmentReasons": [],
        "ownerStatus": None, "isMinimalClone": None, "onchainUpgradeable": None,
    }


def validate(contracts) -> tuple[list[tuple[str, str]], list[dict]]:
    """Return (valid (chain, address) pairs, invalid entries as error records)."""
    if not isinstance(contracts, list) or not contracts:
        raise ValueError("input 'contracts' must be a non-empty list")
    if len(contracts) > MAX_CONTRACTS:
        raise ValueError(f"at most {MAX_CONTRACTS} contracts per run")
    valid, rejected = [], []
    for item in contracts:
        chain = str((item or {}).get("chain", "")).lower()
        address = str((item or {}).get("address", "")).strip()
        if chain not in contract_auditor.CHAINS:
            rejected.append(error_record(chain, address, f"unsupported chain '{chain}'"))
        elif not ADDRESS_RE.match(address):
            rejected.append(error_record(chain, address, "address must be 0x followed by 40 hex characters"))
        else:
            valid.append((chain, address))
    return valid, rejected


def redact(text: str, secret: str | None) -> str:
    """Remove the explorer key if it appears in an error message."""
    if secret:
        text = text.replace(secret, "[redacted]")
    return text


async def run() -> None:
    raw_input = await Actor.get_input() or {}
    include_raw = bool(raw_input.get("includeRawFindings", True))
    api_key = os.environ.get("ETHERSCAN_API_KEY")
    if not api_key:
        await Actor.fail(status_message="ETHERSCAN_API_KEY is not set in the Actor environment.")
        return

    try:
        valid, rejected = validate(raw_input.get("contracts") or DEFAULT_CONTRACTS)
    except ValueError as e:
        await Actor.fail(status_message=str(e))
        return

    records = list(rejected)
    for chain, address in valid:
        try:
            report = contract_auditor.audit_contract(address, chain, None, api_key)
            report = onchain.with_onchain({**report, "address": address, "chain": chain},
                                          ctx_fn=ONCHAIN_FN)
            records.append(to_record(report, chain, address, include_raw))
        except (RuntimeError, ValueError, OSError) as e:
            Actor.log.warning("audit failed for %s on %s", address, chain)
            records.append(error_record(chain, address, redact(str(e), api_key)))
        await asyncio.sleep(PACING_SECONDS)

    if records:
        await Actor.push_data(records)
    Actor.log.info("audited %d contract(s); %d rejected at validation",
                   len(valid), len(rejected))


async def main() -> None:
    async with Actor:
        await run()


if __name__ == "__main__":
    asyncio.run(main())
