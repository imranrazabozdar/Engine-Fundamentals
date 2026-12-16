# New Token Pairs Feed with Risk Score & Tracked Outcome

**See new tokens and how risky they are, then see what actually happened to them.** Each run pulls the newest tokens listed on DexScreener for Ethereum, BNB Chain, Base and Solana, scores each one, and re-checks tokens it found on earlier runs so you can see their outcome since first seen.

```text
HIGH 55/100  bsc  hidden owner; owner can change balance
  since first seen: liquidity removed (LP retained 3%)
LOW 0/100    sol  no red flags found
  since first seen: ok (price +12%, LP retained 96%)
```

**Live daily report:** see today's new token pairs with risk scores and their tracked outcomes at [imranrazabozdar.github.io/Engine-Fundamentals](https://imranrazabozdar.github.io/Engine-Fundamentals/).

## Why this feed

- **Risk and outcome in one row.** Other feeds list new pairs, or score tokens. This one does both and then follows up, so a schedule builds your own measured track record.
- **Honest holder concentration.** Top-10 share excludes DEX pools, locked holders and burn addresses; raw figures count the pool itself and make most new tokens look "98% held by whales".
- **Outcome labels that separate a rug from a dump.** `liquidity_removed` means LP fell far more than the price explains; `price_collapse` means holders sold; a pool with ≥95% locked LP is never labelled a rug.
- **Stablecoin-style issuer controls are context, not alarms.**

## Use it from AI agents (MCP)

Connect Claude, Cursor or any MCP client through Apify's hosted MCP server:

```
https://mcp.apify.com/?actors=rocky_skewer/defi-contract-risk-auditor,rocky_skewer/new-pairs-risk-feed
Authorization: Bearer <YOUR_APIFY_TOKEN>
```

Then ask: "Is this token a honeypot or rug?" or "Which new Solana tokens from the last hour look risky?"

## Input

| Field | Default | Meaning |
|---|---|---|
| `chains` | all four | `eth`, `bsc`, `base`, `sol` |
| `maxTokens` | 10 | New tokens scored per run (max 50) |
| `minLiquidityUsd` | 5000 | Skip thinner pools |
| `maxTrackedTokens` | 10 | Earlier tokens (last 7 days) re-checked per run |

**Tip:** schedule it hourly. History is kept in a named key-value store in your account, so outcomes build up across runs.

## Output

One dataset row per token: `riskLevel`, `riskScore`, `summary`, `flags`, `reasons`, `holderConcentrationPct`, `lpLockedPct`, `buyTaxPct`, `sellTaxPct`, `issuerControls`, pair data (`pairAddress`, `dex`, `ageHours`, `priceUsd`, `liquidityUsd`, `marketCapUsd`), and tracking fields `firstSeenAt`, `priceChangeSinceFirstSeenPct`, `lpRetentionPct`, `outcome`, plus a `dexscreenerUrl` chart link.

Outcome values: `ok`, `price_collapse`, `liquidity_removed`, `severe_drop`, `honeypot`, or empty on the first sighting.

## Data sources

DexScreener public API (new listings, pair data), GoPlus token security (EVM), RugCheck public summary and Solana RPC (Solana). Failed lookups are reported as `riskStatus: unknown` and never lower a score.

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

## Not investment advice

This is automated risk triage. A low score means fewer risk signals were found, not that a token is safe. Use it as one input to your own review.
