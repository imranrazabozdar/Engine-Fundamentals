# DeFi Contract Risk Auditor

Static security triage for EVM smart contracts, returned as structured JSON. It is built for developers, wallets, and AI agents that need a risk check before interacting with a contract.

**What it does:** fetches verified source from the chain's block explorer, scans it for admin-control patterns, and returns a 0–100 static triage score with flags for:

- upgradeable proxy patterns (`delegatecall`, upgrade functions, UUPS and transparent proxies)
- admin vault sweep functions (emergency withdraw, rescue, or sweep functions that can move funds)
- mutable fees, pause switches, address restrictions, and transaction limits
- unverified source

It then **checks the deployed contract on-chain**, because source code shows which admin functions exist but not who can use them today:

- `owner()`: renounced, a wallet, a contract, or no owner function
- EIP-1167 minimal clones, whose logic can never be upgraded
- EIP-1967 proxy slots (implementation, admin, beacon)

The result is a second score, `adjustedRiskScore`, which discounts only controls the chain shows nobody can use. If a lookup fails, the adjusted score equals the static score: a failed check never lowers it.

**What it does not do:** it is not investment advice, not a rating, and not a guarantee that a contract is safe. It reads source code statically. It cannot see runtime behaviour, economic design, or off-chain control. A low score means the scanner found fewer patterns, not that the contract is free of risk. Use it as one input to a review.

## Supported chains

| Value | Chain |
|---|---|
| `eth` | Ethereum |
| `base` | Base |
| `bsc` | BNB Smart Chain |
| `sol` | Solana (SPL mints: market signals only) |

Contracts must be verified on the chain's explorer. Unverified contracts are still scored, with an `unverified_source` flag added.

## Input

```json
{
  "contracts": [
    { "chain": "eth", "address": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2" }
  ],
  "includeRawFindings": true
}
```

- `contracts`: 1 to 25 objects with `chain` and `address` (`0x` followed by 40 hex characters).
- `includeRawFindings`: when `true` (default), each record includes a `rawFindings` object with the matched categories and function names.

## Output

One dataset item per contract.

Example from a live run on a BSC launchpad token (`includeRawFindings: false`). The source contains proxy-style code, but on-chain the token is a minimal clone with renounced ownership, so the adjusted score drops:

```json
{
  "chain": "bsc",
  "address": "0x67b8cadff32994ab5cc22b884a32bec874357777",
  "riskScore": 50.0,
  "riskLevel": "medium",
  "flags": ["upgradeable_proxy"],
  "isUpgradeableProxy": true,
  "hasAdminVaultSweep": false,
  "summary": "Static triage score 50/100 (medium). Flags: upgradeable_proxy. After on-chain checks: 30/100 (medium); minimal clone: logic cannot be upgraded; ownership renounced. Not investment advice.",
  "auditedAt": 1797054255,
  "error": null,
  "adjustedRiskScore": 30.0,
  "adjustedRiskLevel": "medium",
  "adjustmentReasons": ["minimal clone: logic cannot be upgraded", "ownership renounced"],
  "ownerStatus": "renounced",
  "isMinimalClone": true,
  "onchainUpgradeable": false
}
```

The remaining 30 comes from the token's dividend mechanism, which pays out from its own balance.

Example from a live run on WETH9 (Ethereum), with `includeRawFindings: true`. These are the fields from before the on-chain checks were added:

```json
{
  "chain": "eth",
  "address": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2",
  "riskScore": 0.0,
  "riskLevel": "low",
  "flags": [],
  "isUpgradeableProxy": false,
  "hasAdminVaultSweep": false,
  "summary": "Static triage score 0/100 (low). Flags: none. Not investment advice.",
  "auditedAt": 1796574915,
  "error": null,
  "rawFindings": {
    "name": "WETH9",
    "isVerified": true,
    "yieldMechanism": "none_detected",
    "adminPrivileges": {},
    "functions": ["approve", "deposit", "totalSupply", "transfer", "transferFrom", "withdraw"]
  }
}
```

### Fields

| Field | Meaning |
|---|---|
| `riskScore` | Static triage score, 0–100. Not a rating. |
| `riskLevel` | `low` below 15, `medium` from 15 to 50, `high` above 50. |
| `flags` | Admin-control categories found, plus `unverified_source` if applicable. |
| `isUpgradeableProxy` | `true` if upgrade or `delegatecall` patterns were found. |
| `hasAdminVaultSweep` | `true` if emergency withdraw, rescue, or sweep functions were found. |
| `adjustedRiskScore` | `riskScore` minus controls the chain shows nobody can use. Equals `riskScore` when on-chain checks are unavailable. |
| `adjustedRiskLevel` | Level of `adjustedRiskScore`, same thresholds. |
| `adjustmentReasons` | Why the adjusted score differs. |
| `ownerStatus` | `renounced`, `eoa`, `contract`, `no_owner_function` or `unknown`. |
| `isMinimalClone` | `true` for an EIP-1167 clone, whose logic can never be upgraded. |
| `onchainUpgradeable` | `true` for a standard proxy, `false` for a clone, `null` when it cannot be determined. |
| `error` | Set when a contract could not be audited or the input was invalid. Other fields are `null`. |

Errors are returned as records rather than failing the whole run, so one bad address does not block the others.

## Market signals and overall score

Each EVM result also carries live market signals (GoPlus): honeypot, hidden owner, owner can change balances, reclaimable ownership, self-destruct, blacklist, pausable transfers, modifiable tax, high tax, unlocked LP, and top-10 holder concentration **excluding DEX pools, locked holders and burn addresses** (raw top-10 figures count the LP pair itself and make every thin pool look 98% concentrated).

`overallRiskScore` = on-chain adjusted static score + market score (capped at 100), with `overallRiskLevel`. The verdict is never "low" while a heavy flag such as a hidden owner is raised.

Solana mints are scored from RugCheck risks. Mint and freeze authority are reported in `issuerControls` as context and are not scored on their own, so regulated stablecoins such as USDC are not flagged as critical.

## Running it

The hosted Store Actor already includes a pre-configured Etherscan API key set by the publisher, so Store users do not need to supply their own. Runs made through the Store use that shared key, so heavy use may hit its rate limits.

If you run the Actor yourself (for example, from source or a private copy), set your own key as the `ETHERSCAN_API_KEY` environment variable or Apify secret. The key is never returned in output or logs.

## Method

The scoring rules come from the `defi_risk` static audit engine, which is also used for the project's own reports. Function names inside `interface` declarations are ignored, because an interface only describes another contract and nothing in it runs on the contract being audited.

`adjustedRiskScore` applies these discounts on top of the static score:

- the upgradeable-proxy weight, when the contract is a minimal clone, or when no proxy slot is set and the only evidence was a bare `delegatecall` (common in library code)
- owner-only controls (fees, pause, blacklists, limits, sweeps), when `owner()` is renounced and no proxy admin or role-based access control remains

Role-based access control (`grantRole`, `hasRole`) blocks the owner discount, because roles can still act after ownership is renounced.
