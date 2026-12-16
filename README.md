# Token & Contract Risk Scanner: Honeypots, Hidden Owners, Rug Signals

**Honeypot checker and rug pull checker for crypto tokens.** A token scanner for traders, researchers, no-code users and AI agents. **Check a token before you touch it.** Paste up to 25 token or contract addresses on Ethereum, BNB Chain, Base or Solana and get back a clear verdict (low, medium or high), a 0–100 risk score and plain-English reasons, as structured JSON for people, bots and AI agents. Results export to Excel or CSV from the dataset.

```text
HIGH 55/100  bsc 0xc85f…7777
  • hidden owner
  • owner can change holder balances
LOW 0/100    sol USDC
  • issuer controls (mint, freeze) listed as context, not scored
```

**Live daily report:** see today's new token pairs with risk scores and their tracked outcomes at [imranrazabozdar.github.io/Engine-Fundamentals](https://imranrazabozdar.github.io/Engine-Fundamentals/).

## Why this scanner

Most token checkers show one data source. This one combines three independent views and reports where they disagree:

| What we check | Why it matters |
|---|---|
| **Source code audit** of the verified contract | Finds admin powers: sweep or withdraw functions, mutable fees, pause switches, blacklists, upgradeable proxies |
| **Live on-chain state** | Shows whether those powers can still be used: ownership renounced, minimal clone that can never be upgraded, proxy admin slots |
| **Market behaviour signals** | Honeypot, hidden owner, owner can change balances, tax changes, unlocked LP, holder concentration |

Design choices that keep results honest:

- **Holder concentration excludes DEX pools, locked holders and burn addresses.** A raw top-10 figure counts the liquidity pool itself, which makes almost every new token look "98% held by whales".
- **A heavy red flag is never hidden by a calm verdict.** A hidden owner or balance-changing owner always pushes the overall score up.
- **Stablecoin issuer controls are context, not alarms.** USDC keeps mint and freeze authority by design; that is listed in `issuerControls`, not scored as critical.
- **Failed lookups never lower a score.** If a data source is unavailable the result says `unknown` and keeps the stricter score.
- **Interfaces are ignored.** Functions declared in imported interfaces (for example a DEX factory's `setFeeTo`) are not mistaken for the token's own admin functions.

## Use cases

- **Pre-trade check:** run one address before buying or approving a token.
- **Launch screening:** score every new pair from your own feed and drop the high-risk ones.
- **AI agents and bots:** a structured JSON verdict an agent can act on, with reasons it can quote.
- **Wallet and dashboard warnings:** show users a risk badge with the reasons behind it.

## Details

The source audit fetches verified source from the chain's block explorer and flags:

- upgradeable proxy patterns (`delegatecall`, upgrade functions, UUPS and transparent proxies)
- admin vault sweep functions (emergency withdraw, rescue, or sweep functions that can move funds)
- mutable fees, pause switches, address restrictions, and transaction limits
- unverified source

The on-chain check reads `owner()` (renounced, wallet, contract, or none), detects EIP-1167 minimal clones and reads EIP-1967 proxy slots. The resulting `adjustedRiskScore` discounts only controls the chain shows nobody can use.

**What it does not do:** it is not investment advice, not a rating, and not a guarantee that a token is safe. It cannot see off-chain control or economic design. A low score means fewer risk signals were found, not that there is no risk. Use it as one input to your own review.

## Use it from AI agents (MCP)

Connect Claude, Cursor or any MCP client through Apify's hosted MCP server:

```
https://mcp.apify.com/?actors=rocky_skewer/defi-contract-risk-auditor,rocky_skewer/new-pairs-risk-feed
Authorization: Bearer <YOUR_APIFY_TOKEN>
```

Then ask: "Is this token a honeypot or rug?" or "Which new Solana tokens from the last hour look risky?"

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

## Measured track record

Measured on the feed's own history, as of 16 Dec 2026 (last 12 days):

| First risk level | Tokens tracked 12h+ | Bad outcome | Bad rate |
|---|---|---|---|
| low | 223 | 4 | 1.8% |
| medium | 31 | 2 | 6.5% |
| high | 5 | 2 | 40% |

- **Sample:** 108 hourly runs, 470 tokens scored, 262 with an outcome tracked for at least 12 hours.
- **"Bad outcome"** means liquidity was removed or a honeypot was detected after the first scan.
- **Price collapse** is counted separately (83 low-risk tokens). A locked LP at 95% or more is treated as a price collapse, not a rug.
- **Caveats:** the high-risk and medium-risk samples are too small to read as a rate. Results are from a short window and will change as more data comes in. Tokens are followed for 7 days after the scan.

## Running it

The hosted Store Actor already includes a pre-configured Etherscan API key set by the publisher, so Store users do not need to supply their own. Runs made through the Store use that shared key, so heavy use may hit its rate limits.

If you run the Actor yourself (for example, from source or a private copy), set your own key as the `ETHERSCAN_API_KEY` environment variable or Apify secret. The key is never returned in output or logs.

## Method

The scoring rules come from the `defi_risk` static audit engine, which is also used for the project's own reports. Function names inside `interface` declarations are ignored, because an interface only describes another contract and nothing in it runs on the contract being audited.

`adjustedRiskScore` applies these discounts on top of the static score:

- the upgradeable-proxy weight, when the contract is a minimal clone, or when no proxy slot is set and the only evidence was a bare `delegatecall` (common in library code)
- owner-only controls (fees, pause, blacklists, limits, sweeps), when `owner()` is renounced and no proxy admin or role-based access control remains

Role-based access control (`grantRole`, `hasRole`) blocks the owner discount, because roles can still act after ownership is renounced.
