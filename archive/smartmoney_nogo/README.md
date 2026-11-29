# smartmoney — archived as completed NO-GO

Wallet-based copy-trading and wallet-consensus signals were tested in three stages:

1. Phase 1: top-200 wallet ranking, Sharpe/drawdown/PF on trades, leaderboard pre-filter.
2. Phase 2: 70/30 ablation on BTC/ETH/SOL 4H. No layer passed GO.
3. Zero-lookahead wide-universe test (11 coins >= $15M 24h volume, pre-2026-03-24 wallet
   selection, OOS 2026-03-24 to 2026-11-29). Result: NO-GO for every layer. The baseline has
   474 OOS trades, PF 0.83 and expectancy -0.082R. Filtered layers have too few trades and
   PF below 1.

Code is kept for reference. It is not maintained, and imports now point to
`archive/smartmoney_nogo/` rather than the `smartmoney` package.
