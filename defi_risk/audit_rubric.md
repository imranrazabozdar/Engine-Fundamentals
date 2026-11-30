# Smart-contract security triage rubric

Use with `python -m defi_risk.cli audit-contract`. The script is pattern-based. It produces
leads, not conclusions. Every item marked **Confirm** needs a human read of the code.

## 0. Provenance
- [ ] Source is verified on the explorer, or a local file with a known commit hash (Confirm)
- [ ] Compiler version and optimiser settings recorded
- [ ] Deployed bytecode matches the verified source (Confirm with a compile diff)
- [ ] Deployer and owner addresses identified; owner is a multisig or timelock, not an EOA

## 1. Yield architecture
Classification from `yield_mechanism`:

| Class | Meaning | Default risk |
|---|---|---|
| `external_protocol_routing` | Funds routed to a DEX, lender or staking contract | Low to medium. Check the counterparty. |
| `mixed_external_and_internal_balance_payout` | Both external routing and payouts from `address(this).balance` | High. Confirm where payouts are funded. |
| `unbacked_internal_balance_payout` | Payouts from the contract's own ETH/BNB balance with no external revenue | Critical. Ponzi-shaped unless the balance is provably fee revenue. |
| `none_detected` | No yield logic matched | Confirm the pattern list did not miss a custom mechanism. |

- [ ] **Confirm** the source of every value that is paid out. Trace balance inflows to fees or to deposits.
- [ ] Check that the payout formula does not pay more than the balance it draws from.
- [ ] Check for referral or pyramid recursion (a payout that depends on new deposits).

## 2. Privileged admin controls
Each matched category adds to `risk_score`.

| Category | Patterns | Questions to answer |
|---|---|---|
| `mutable_fees` | `setFee`, `setTax`, `setBuyTax`, `setSellTax` | Is there a hard cap? Can the owner set it to 100%? |
| `pause_switch` | `pause`, `enableTrading`, `setTradingEnabled` | Can the owner stop withdrawals or sells? |
| `address_restrictions` | `isBlacklisted`, `setBot`, `blockAddress` | Can the owner block a holder from selling? |
| `transaction_limits` | `maxTxAmount`, `setMaxWallet` | Can limits be lowered after launch to trap holders? |
| `upgradeable_proxy` | `delegatecall`, `upgradeTo`, UUPS, transparent proxy | Who can upgrade? Is there a timelock? Can the logic be swapped to drain funds? |
| `admin_vault_sweep` | `emergencyWithdraw`, `rescueTokens`, `sweep` | Can the owner move user funds? Is it limited to tokens sent by mistake? |

- [ ] **Confirm** each control's access modifier and whether it can touch user balances.
- [ ] Check that every `onlyOwner` path is listed, and that ownership can be renounced or transferred to a timelock.

## 3. Standard checks
- [ ] Reentrancy: external calls (`call`, `transfer`, token hooks) happen after state updates, or behind a reentrancy guard
- [ ] Integer arithmetic on the compiler version in use (checked by default from 0.8)
- [ ] Access control on `initialize` for proxies (no unprotected re-initialisation)
- [ ] Oracle use: price is read from a TWAP or a robust oracle, not a single-pool spot price
- [ ] Approvals: unlimited approvals are not granted to contracts that can be upgraded
- [ ] Signature replay protection (nonces and chain id) for any `permit` or meta-transaction

## 4. Tokenomics and liquidity (see `check-pool`)
- [ ] Top-10 holder share (excluding burn and locker addresses)
- [ ] Liquidity to market-cap ratio (`lp_usd / market_cap_usd`). Thin pools are easy to exit against.
- [ ] LP tokens locked or burned, with lock expiry
- [ ] Deployment-block clustering: wallets that received supply in the first blocks

## 5. Scoring
`risk_score` is a triage number from 0 to 100, not a rating.

| Component | Points |
|---|---|
| Unbacked internal balance payout | 30 |
| Mixed external and internal payout | 15 |
| External protocol routing | 5 |
| Each admin category matched | 8 to 20 (see `WEIGHTS` in `contract_auditor.py`) |
| More than 10 owner-gated functions | 5 |
| Source not verified | 10 |

Interpretation: 0 to 20 low triage priority; 20 to 50 review the flagged categories; above 50
treat as high risk until the Confirm items are cleared.

## 6. Output to record
Save the report with `audit-contract --json`. The result is stored in `contract_audits`
in `data/defi_risk.db`. Record the reviewer, date, and which Confirm items were cleared.
