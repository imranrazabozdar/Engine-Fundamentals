# DeFi Contract Risk Auditor

Static security triage for EVM smart contracts, returned as structured JSON. It is built for developers, wallets, and AI agents that need a risk check before interacting with a contract.

**What it does:** fetches verified source from the chain's block explorer, scans it for admin-control patterns, and returns a 0–100 static triage score with flags for:

- upgradeable proxy patterns (`delegatecall`, upgrade functions, UUPS and transparent proxies)
- admin vault sweep functions (emergency withdraw, rescue, or sweep functions that can move funds)
- mutable fees, pause switches, address restrictions, and transaction limits
- unverified source

**What it does not do:** it is not investment advice, not a rating, and not a guarantee that a contract is safe. It reads source code statically. It cannot see runtime behaviour, economic design, or off-chain control. A low score means the scanner found fewer patterns, not that the contract is free of risk. Use it as one input to a review.

## Supported chains

| Value | Chain |
|---|---|
| `eth` | Ethereum |
| `base` | Base |
| `bsc` | BNB Smart Chain |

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

One dataset item per contract. Example from a live run on WETH9 (Ethereum), with `includeRawFindings: true`:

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
| `error` | Set when a contract could not be audited or the input was invalid. Other fields are `null`. |

Errors are returned as records rather than failing the whole run, so one bad address does not block the others.

## Running it

The hosted Store Actor already includes a pre-configured Etherscan API key set by the publisher, so Store users do not need to supply their own. Runs made through the Store use that shared key, so heavy use may hit its rate limits.

If you run the Actor yourself (for example, from source or a private copy), set your own key as the `ETHERSCAN_API_KEY` environment variable or Apify secret. The key is never returned in output or logs.

## Method

The scoring rules come from the `defi_risk` static audit engine, which is also used for the project's own reports. Those rules are documented in the repository. The Actor adds no new rules. It only validates input and maps results to the output above.
