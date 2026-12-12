# MCP directory listings: ready to paste

Both Actors are served through Apify's hosted MCP server, so no separate server code is needed.
Each user connects with their own Apify API token and pays per result as on the Store.

---

## Common fields

**Name:** Token Risk Scanner & New Pairs Risk Feed (via Apify)

**Short description (≤ 160 chars):**
Ask "is this token a rug or honeypot?" and get a verdict with reasons. Plus a feed of new token pairs with risk scores and tracked outcomes.

**Long description:**
Two crypto risk tools for AI agents, served through Apify's MCP server.

1. **Token & Contract Risk Scanner** (`rocky_skewer/defi-contract-risk-auditor`): give a list of `{chain, address}` on Ethereum, BNB Chain, Base or Solana. Returns one JSON verdict per token: `overallRiskLevel` (low/medium/high), `overallRiskScore` 0–100, a plain-English summary, and flags such as honeypot, hidden owner, owner can change balances, unlocked LP, holder concentration (excluding DEX pools, locked and burn addresses), upgradeable proxy and admin withdraw functions. It combines a source-code audit, live on-chain state (renounced ownership, minimal clones, proxy slots) and market signals.
2. **New Pairs Risk Feed** (`rocky_skewer/new-pairs-risk-feed`): the newest DexScreener token pairs with a risk verdict, and for tokens seen on earlier runs, the outcome since first seen (ok, price collapse, liquidity removed, honeypot).

What makes it different: verdicts come with reasons, holder concentration excludes liquidity pools, stablecoin issuer controls are reported as context instead of alarms, failed lookups never lower a score, and outcomes are tracked and published. Not investment advice.

**Tags / categories:** crypto, blockchain, security, web3, defi, solana, ethereum, token-analysis, finance

**Links:**
- Scanner: https://apify.com/rocky_skewer/defi-contract-risk-auditor
- Feed: https://apify.com/rocky_skewer/new-pairs-risk-feed
- Daily public report: https://imranrazabozdar.github.io/Engine-Fundamentals/
- Source: https://github.com/imranrazabozdar/Engine-Fundamentals

**Example prompts:**
- "Is 0xc85f17725c6aa68a873339ee07d01d020af27777 on BSC a honeypot or rug?"
- "Check these three tokens before I buy and rank them by risk."
- "What new tokens launched in the last hour on Solana, and which look risky?"

---

## Connection config

**Remote (streamable HTTP), recommended:**

```
URL: https://mcp.apify.com/?actors=rocky_skewer/defi-contract-risk-auditor,rocky_skewer/new-pairs-risk-feed
Header: Authorization: Bearer <YOUR_APIFY_TOKEN>
```

**Claude Desktop / generic MCP client (local, via npx):**

```json
{
  "mcpServers": {
    "token-risk": {
      "command": "npx",
      "args": ["-y", "@apify/actors-mcp-server",
               "--actors", "rocky_skewer/defi-contract-risk-auditor,rocky_skewer/new-pairs-risk-feed"],
      "env": { "APIFY_TOKEN": "<YOUR_APIFY_TOKEN>" }
    }
  }
}
```

Users get a token at https://console.apify.com/settings/integrations (free account includes monthly credit).

---

## Where to submit

| Directory | How |
|---|---|
| **mcp.so** | Sign in → "Submit" → paste name, description, config, GitHub link |
| **Smithery** (smithery.ai) | Sign in with GitHub → "Add server" → choose remote/HTTP → paste URL and descriptions |
| **Glama** (glama.ai/mcp/servers) | "Add server" → GitHub link + description; Glama reads the repo README |
| **PulseMCP** (pulsemcp.com) | "Submit" form → name, URL, description |

Submit the same text everywhere; directories favour listings with example prompts and a working config.
