# Hyperliquid Smart-Money Research — Phase 1

Collects public Hyperliquid data, stores it locally, and ranks wallets to find
the best **swing traders** (average holding time > 4h).

Phase 1 covers:

1. Leaderboard snapshot and full fill history for the top 200 wallets.
2. Candles (1H and 4H), funding history and open-interest snapshots for
   BTC, ETH, SOL, HYPE and SUI.
3. Storage in SQLite, with Parquet export.
4. Wallet ranking by max drawdown, Sharpe, consistency, trade count and
   average holding time, then the top 20 output.

## Layout

```
smartmoney/
  config.py          endpoints, coins, intervals, window, ranking weights, paths
  hl_api.py          HTTP client for /info and the leaderboard (throttling, retries, pagination)
  storage.py         SQLite schema, idempotent upserts, resume state, Parquet export
  ingest_wallets.py  leaderboard snapshot + per-wallet fill history
  ingest_market.py   candles, funding, open-interest snapshot
  metrics.py         per-wallet metrics from fills (pure functions, no I/O)
  ranking.py         metric table, swing filter, weighted percentile ranking
  cli.py             command-line entry point
tests/test_metrics.py  offline unit tests for the metric maths
```

## Setup

```bash
pip install -r requirements.txt
```

## Usage

Run from the repository root.

```bash
python -m smartmoney.cli all          # full pipeline (first run can take a long time)
python -m smartmoney.cli wallets      # leaderboard + top-200 fills
python -m smartmoney.cli market       # candles + funding for the 5 coins
python -m smartmoney.cli oi           # open-interest snapshot
python -m smartmoney.cli export       # SQLite -> data/parquet/*.parquet
python -m smartmoney.cli rank         # metrics + top-20 swing traders
python -m smartmoney.cli market --days 30   # shorter window
python3 -m unittest discover -s tests       # offline tests
```

Outputs:

| File | Contents |
|---|---|
| `data/smartmoney.sqlite` | all raw data (`leaderboard`, `fills`, `candles`, `funding`, `open_interest`, `fetch_state`) |
| `data/parquet/*.parquet` | the same core tables as Parquet |
| `data/output/all_wallet_metrics.csv` | metrics for every fetched wallet |
| `data/output/top_swing_traders.csv` | top 20 swing traders with rank and score |

The pipeline is **resumable**. Cursors for fills, candles and funding are stored
in `fetch_state`, so a rerun continues where it stopped and does not refetch
data.

## Metric definitions

| Metric | Definition |
|---|---|
| Net PnL per fill | `closed_pnl − fee` |
| Daily return | daily net PnL ÷ wallet's current account value (leaderboard) |
| Sharpe | `mean(daily return) / std(daily return) × √365`, with 0-PnL days included |
| Max drawdown | largest peak-to-trough fall of cumulative net PnL, as % of account value |
| Consistency | share of active weeks with positive net PnL |
| Trade count | number of closing fills (fills that realise PnL) |
| Avg hold time | per coin, time from flat → open to flat again (position rebuilt from fill sizes; flips through zero split trades) |

**Swing filter:** `avg_hold_hours > 4`.

**Ranking:** each metric is converted to a percentile (lower drawdown is better).
The score is the weighted mean of those percentiles. Weights are in
`config.RANK_WEIGHTS`.

## Known limits of the public API (read before trusting results)

- **Candle depth is limited.** `candleSnapshot` returns only recent history.
  In testing, 4H candles were absent for Jan 2024 and present from Jan 2025,
  so **3 years of candles is likely not available** from this endpoint. Check
  the actual coverage with the query below. The stored depth
  is whatever the API returns, and `candles` shows the real coverage per coin.
- **Open interest has no history endpoint.** Only the current value is public.
  Run `python -m smartmoney.cli oi` on a schedule (for example hourly with cron)
  to build an OI history from now on.
- **Drawdown and Sharpe use the current account value as capital.** Historical
  account size and deposits/withdrawals are not public, so these are approximations.
- **Leaderboard ranking is by all-time PnL.** The top 200 wallets are chosen on
  that basis. This favours large, long-running accounts.
- **Fills are truncated at the API's history limit**, which may be earlier than 3 years.
- Hyperliquid fill records are not labelled by strategy. "Swing" here is a
  holding-time proxy only.

## Checking coverage

```bash
sqlite3 data/smartmoney.sqlite "SELECT coin, interval, MIN(datetime(t/1000,'unixepoch')), MAX(datetime(t/1000,'unixepoch')), COUNT(*) FROM candles GROUP BY 1,2;"
sqlite3 data/smartmoney.sqlite "SELECT COUNT(DISTINCT user), COUNT(*), MIN(datetime(time/1000,'unixepoch')) FROM fills;"
```

## Next steps (Phase 2)

- Schedule `oi` snapshots and an incremental `all` run.
- Add per-wallet coin exposure and entry-vs-funding analysis.
- Validate the top 20 by out-of-sample checks on the most recent months.
