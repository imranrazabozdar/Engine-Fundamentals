# Owner checklist: steps only you can do

Everything else is automated or done. Tick these off in any order.

## 1. MCP directories (≈5 min each)
Copy text from `docs/mcp_listings.md`.
- [ ] **mcp.so**: sign in → Submit → paste name, description, config, GitHub link
- [ ] **smithery.ai**: sign in with GitHub → Add server → remote/HTTP → paste
- [ ] **glama.ai/mcp/servers**: Add server → GitHub link + description
- [ ] **pulsemcp.com**: Submit form

## 2. GitHub repo topics (1 min)
Repo page → ⚙ next to "About" → Topics, add:
`crypto token-security honeypot-detector rug-pull defi solana ethereum apify-actor mcp web3-security`
Also paste the daily page URL in the "Website" field:
`https://imranrazabozdar.github.io/Engine-Fundamentals/`

## 3. n8n template (≈10 min, needs a free n8n account)
1. n8n → Workflows → Import from file → `integrations/n8n_new_pairs_risk_alerts.json`
2. Test it: add a Header Auth credential (`Authorization` = `Bearer <your Apify token>`), a Telegram credential and your chat id, run once.
3. Submit to the gallery: n8n.io/creators → Submit template. Title: "New token pairs risk alerts to Telegram". Description: first lines of `actors/new-pairs-feed/README.md`.

## 4. "Awesome" lists on GitHub (≈5 min each, optional)
Open a pull request adding this line under a security/tools section:
`- [Token Risk Scanner](https://apify.com/rocky_skewer/defi-contract-risk-auditor) - Honeypot, hidden owner and rug signals for ETH, BSC, Base and Solana tokens, with verdict, reasons and a public track record.`
Good targets: search GitHub for "awesome web3 security", "awesome mcp servers", "awesome solana".
Only add it where the list's rules allow tools like this.

## 5. Optional: track record on the daily page
GitHub repo → Settings → Secrets and variables → Actions → New secret `APIFY_TOKEN` (from Apify console → Settings → API & Integrations).

## 6. Later (I prepare, you post)
- [ ] dev.to article with the measured track record: drafted after 13 Dec, you post it.
- [ ] Check Apify quality score (Insights) in 1–2 days; screenshot the tips.
- [ ] Search Console → Performance after a week.
