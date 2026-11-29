"""Command-line entry point.

Usage (from the repo root):
    python -m smartmoney.cli all               # full pipeline
    python -m smartmoney.cli wallets           # leaderboard + top-200 fills
    python -m smartmoney.cli market            # candles + funding
    python -m smartmoney.cli oi                # open-interest snapshot (run on a schedule)
    python -m smartmoney.cli export            # SQLite -> Parquet
    python -m smartmoney.cli rank              # metrics + top-20 swing traders
"""
from __future__ import annotations

import argparse
import logging

from . import config, storage
from .hl_api import HyperliquidClient

log = logging.getLogger("smartmoney")


def cmd_wallets(args, conn, client):
    from .ingest_wallets import ingest_wallets
    ingest_wallets(conn, client, history_days=args.days)


def cmd_market(args, conn, client):
    from .ingest_market import ingest_candles, ingest_funding
    ingest_candles(conn, client, history_days=args.days)
    ingest_funding(conn, client, history_days=args.days)


def cmd_oi(args, conn, client):
    from .ingest_market import snapshot_open_interest
    snapshot_open_interest(conn, client)


def cmd_export(args, conn, client):
    counts = storage.export_parquet(conn)
    for table, n in counts.items():
        log.info("%s.parquet: %d rows", table, n)


SHOW_COLS = ["rank", "address", "round_trips", "median_hold_hours", "win_rate",
             "profit_factor", "r_expectancy", "consistency", "net_pnl", "score"]


def cmd_rank(args, conn, client):
    import pandas as pd
    from .ranking import apply_gates, build_wallet_table, rank_swing_traders
    table = build_wallet_table(conn)
    config.OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    table.to_csv(config.OUTPUT_DIR / "all_wallet_metrics.csv", index=False)
    top = rank_swing_traders(table)
    top.to_csv(config.OUTPUT_DIR / "top_swing_traders.csv", index=False)
    log.info("Wallets with metrics: %d; passing gates: %d",
             len(table), len(apply_gates(table)))
    if top.empty:
        print("No wallets passed the gates.")
        return
    with pd.option_context("display.width", 220, "display.max_columns", 20,
                           "display.float_format", "{:.3f}".format):
        print(top[SHOW_COLS].to_string(index=False))


def cmd_all(args, conn, client):
    cmd_wallets(args, conn, client)
    cmd_market(args, conn, client)
    cmd_oi(args, conn, client)
    cmd_export(args, conn, client)
    cmd_rank(args, conn, client)


def cmd_phase2(args, conn, client):
    """Step 1 discipline filter (relaxed selection) + Step 2 OOS ablation."""
    import pandas as pd
    from .discipline import relaxed_top, run_discipline
    from .backtest import run_phase2
    table, trades, _ = run_discipline(conn)
    table.to_csv(config.OUTPUT_DIR / "discipline_gates.csv", index=False)
    top = relaxed_top(table, trades)
    top.to_csv(config.OUTPUT_DIR / "disciplined_swing_traders.csv", index=False)
    trades[trades["user"].isin(top["address"])].to_csv(
        config.OUTPUT_DIR / "disciplined_trades.csv", index=False)
    with pd.option_context("display.width", 220, "display.float_format", "{:.3f}".format):
        print(top.to_string(index=False))
    table_oos, info = run_phase2(conn, trades[trades["user"].isin(top["address"])])
    table_oos.to_csv(config.OUTPUT_DIR / "phase2_oos_comparison.csv")
    print(info)
    with pd.option_context("display.width", 220, "display.float_format", "{:.3f}".format):
        print(table_oos.to_string())


COMMANDS = {
    "wallets": cmd_wallets, "market": cmd_market, "oi": cmd_oi,
    "export": cmd_export, "rank": cmd_rank, "all": cmd_all, "phase2": cmd_phase2,
}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="smartmoney")
    parser.add_argument("command", choices=COMMANDS)
    parser.add_argument("--days", type=int, default=config.HISTORY_DAYS,
                        help="history window in days (default: 3 years)")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    conn = storage.connect()
    try:
        COMMANDS[args.command](args, conn, HyperliquidClient())
    finally:
        conn.close()


if __name__ == "__main__":
    main()
