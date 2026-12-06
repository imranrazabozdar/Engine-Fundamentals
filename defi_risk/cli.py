"""Command-line interface.

    python -m defi_risk.cli audit-contract --address 0x... --chain eth
    python -m defi_risk.cli audit-contract --file Token.sol
    python -m defi_risk.cli analyze-flows --address 0x... --csv events.csv
    python -m defi_risk.cli sim-curve --virtual-quote 30000 --virtual-token 1e9 --real-quote 0 --position-usd 1000
    python -m defi_risk.cli check-pool --token <addr> --chain sol

Add --json to any command for machine-readable output. Results are also written to
data/defi_risk.db.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

import requests

from . import contract_auditor, curve_modeler, db, flow_sustainability, launch_scanner

from .env import ENV_FILE, load_env_file  # noqa: E402  (re-exported for callers and tests)

ROOT_DATA = Path(__file__).resolve().parents[1] / "data"


def _dump(obj, as_json: bool) -> None:
    if as_json:
        print(json.dumps(obj, indent=2, default=str))


def _fmt_pct(x) -> str:
    return "n/a" if x is None else f"{x:.2f}%"


def cmd_audit(args) -> int:
    try:
        rep = contract_auditor.audit_contract(args.address, args.chain, args.file, args.api_key)
    except (RuntimeError, ValueError, OSError) as e:
        print(f"audit failed: {e}", file=sys.stderr)
        return 2
    conn = db.connect()
    db.save_audit(conn, {**rep, "address": rep["address"] or args.file, "chain": rep["chain"]})
    if args.json:
        _dump(rep, True)
        return 0
    print(f"Contract        : {rep['name']} ({rep['address']}, {rep['chain']})")
    print(f"Source          : {rep['source']}")
    print(f"Verified        : {rep['is_verified']}")
    print(f"Yield mechanism : {rep['yield_mechanism']}")
    print(f"Risk score      : {rep['risk_score']:.0f} / 100 (triage, not a rating)")
    print("Admin privileges:")
    if not rep["admin_privileges"]:
        print("  none matched")
    for k, v in rep["admin_privileges"].items():
        print(f"  {k}: {v}")
    return 0


def _events_from_explorer(args):
    """Fetch and decode explorer logs for --address on --chain into the flow event shape."""
    topics = tuple(t.strip() for t in args.events.split(",") if t.strip())
    if args.holder and "Transfer" not in topics:
        topics = ("Transfer",)
    raw, used = contract_auditor.fetch_logs(
        args.address, args.chain, days=args.days, topics=topics, api_key=args.api_key,
        rpc_url=args.rpc_url, source=args.source)
    decoded_logs = contract_auditor.decode_logs(raw)
    args.log_source = used
    price = args.price_usd
    if price is None:
        price = launch_scanner.fetch_price_usd(args.address, args.chain)
        if price is None:
            raise ValueError("no DEX price for this address; pass --price-usd")
    mode = "holder" if args.holder else "contract"
    return flow_sustainability.events_from_logs(decoded_logs, price_usd=price,
                                                decimals=args.decimals, mode=mode,
                                                holder=args.holder), price, len(decoded_logs)


def cmd_flows(args) -> int:
    if not args.csv and not args.chain:
        print("analyze-flows needs --csv or --chain", file=sys.stderr)
        return 2
    try:
        if args.chain:
            events, price, n_logs = _events_from_explorer(args)
            source = f"{args.log_source} {args.chain}, {n_logs} decoded logs, price {price:g} USD"
            res = flow_sustainability.analyse_events(events, args.start_reserve,
                                                     args.consecutive, args.coverage_threshold)
        else:
            source = f"csv {args.csv}"
            res = flow_sustainability.analyse(args.csv, args.start_reserve, args.consecutive,
                                              args.coverage_threshold)
    except (ValueError, OSError, RuntimeError) as e:
        print(f"flow analysis failed: {e}", file=sys.stderr)
        return 2
    res["source"] = source
    daily = res.pop("daily")
    conn = db.connect()
    rows = daily.reset_index().rename(columns={"index": "date"}).assign(
        date=lambda d: d["date"].dt.strftime("%Y-%m-%d")).to_dict("records")
    db.save_flows(conn, args.address, [
        {"date": r["date"], "daily_inflow": r["daily_inflow"], "daily_outflow": r["daily_outflow"],
         "net_flow": r["net_flow"], "cumulative_net": r["cumulative_net"],
         "outflow_inflow_ratio": None if r["outflow_inflow_ratio"] != r["outflow_inflow_ratio"]
         else r["outflow_inflow_ratio"]} for r in rows])
    if args.json:
        _dump(res, True)
        return 0
    print(f"Source            : {res['source']}")
    print(f"Days analysed     : {res['days']}")
    print(f"Total inflow/out  : {res['total_inflow']:,.0f} / {res['total_outflow']:,.0f} USD")
    print(f"Latest cumulative : {res['latest_cumulative_net']:,.0f} USD")
    print(f"7d net velocity   : {res['latest_velocity_7d']:,.0f} USD/day")
    print(f"Coverage (days)   : {res['latest_coverage_days']:.1f}")
    if not res["alerts"]:
        print("Alerts            : none")
    else:
        print(f"Alerts ({len(res['alerts'])}):")
        for a in res["alerts"][-20:]:
            print(f"  {a['date']}  {a['alert']}")
    return 0


def cmd_curve(args) -> int:
    try:
        curve = curve_modeler.Curve(args.virtual_quote, args.virtual_token,
                                    args.real_quote, args.real_token)
        mults = [float(x) for x in args.multipliers.split(",")]
        rep = curve_modeler.curve_report(curve, args.position_usd, mults, args.fee_pct)
    except ValueError as e:
        print(f"curve error: {e}", file=sys.stderr)
        return 2
    conn = db.connect()
    ts = db.now()
    for t in rep["targets"]:
        db.save_curve(conn, {"token_address": args.token, "target_multiplier": t["multiplier"],
                             "required_inflow_usd": t["required_inflow_usd"],
                             "simulated_exit_slippage_pct": rep["exit_slippage_pct"],
                             "timestamp": ts})
    if args.json:
        _dump(rep, True)
        return 0
    print(f"Spot price       : {rep['price']:.10g} quote per token")
    print(f"Constant k       : {rep['k']:.6g}")
    print("Inflow to reach target price:")
    for t in rep["targets"]:
        print(f"  {t['multiplier']:>4g}x  price {t['target_price']:.6g}  "
              f"inflow {t['required_inflow_usd']:,.2f} USD")
    print(f"Position         : {rep['position_usd']:,.2f} USD")
    print(f"Entry impact     : {rep['entry_impact_pct']:.3f}%")
    print(f"Exit slippage    : {rep['exit_slippage_pct']:.3f}%")
    print(f"Round trip loss  : {rep['round_trip_slippage_pct']:.3f}% (fee {args.fee_pct}% per leg)")
    return 0


def cmd_pool(args) -> int:
    lockers = {a.strip() for a in args.lockers.split(",") if a.strip()} if args.lockers else None
    try:
        rec = launch_scanner.scan_token(args.token, args.chain, args.holders_json,
                                        args.lp_holders_json, lockers, args.deploy_block,
                                        args.window, args.total_supply)
    except (ValueError, OSError) as e:
        print(f"pool check failed: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # network or RPC failure: report and exit non-zero
        print(f"pool check failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    db.save_pool(db.connect(), {**rec, "checked_at": db.now()})
    if args.json:
        _dump(rec, True)
        return 0
    print(f"Token            : {rec['token_address']} ({rec['chain']})")
    print(f"Pool / DEX       : {rec['pool_type']}")
    print(f"LP (USD)         : {rec['lp_usd'] if rec['lp_usd'] is None else f'{rec['lp_usd']:,.0f}'}")
    mc = rec["market_cap_usd"]
    print(f"Market cap (USD) : {mc if not mc else f'{mc:,.0f}'}")
    ratio = rec["lp_to_mcap_ratio"]
    print(f"LP / MCap        : {'n/a' if ratio is None else f'{ratio:.4f}'}")
    print(f"Top-10 holders   : {_fmt_pct(rec['top10_holder_pct'])}")
    print(f"Deploy-block cl. : {_fmt_pct(rec['initial_block_cluster_pct'])}")
    print(f"LP locked/burned : {_fmt_pct(rec['lp_locked_pct'])}")
    print(f"Mint authority   : {rec['mint_authority'] or 'none / n/a'}")
    print(f"Freeze authority : {rec['freeze_authority'] or 'none / n/a'}")
    print(f"Sellable (verif.): {rec['sellable_verified']}")
    hp = rec.get("is_honeypot")
    print(f"Honeypot (GoPlus): {'unknown' if hp is None else ('YES' if hp else 'no')}")
    print(f"Buy / sell tax   : {_fmt_pct(rec.get('buy_tax_pct'))} / {_fmt_pct(rec.get('sell_tax_pct'))}")
    mint = rec.get("is_mintable")
    proxy = rec.get("is_proxy")
    print(f"Mintable / proxy : {'unknown' if mint is None else bool(mint)} / "
          f"{'unknown' if proxy is None else bool(proxy)}")
    for n in rec["notes"]:
        print(f"note: {n}")
    return 0


def cmd_discover(args) -> int:
    chains = tuple("sol" if c == "solana" else c for c in args.chains.split(","))
    try:
        res = launch_scanner.discover(args.min_lp_usd, args.min_lp_mcap, args.limit, chains,
                                      safe_only=args.safe_only)
    except (requests.RequestException, ValueError) as e:
        print(f"discovery failed: {e}", file=sys.stderr)
        return 2
    conn = db.connect()
    ts = db.now()
    known = {(r[0], r[1]) for r in conn.execute("SELECT token_address, chain FROM pool_metrics")}
    net_new = [r for r in res["qualified"] if (r["token_address"], r["chain"]) not in known]
    for rec in res["qualified"]:
        db.save_pool(conn, {**rec, "checked_at": ts})
    audit = launch_scanner.run_evm_audits(conn, res)
    d = audit["discovery"]
    print(f"EVM audits (discovery): {d.get('audited', 0)} saved "
          f"({d.get('queued_qualifying', 0)} qualifying pool(s) queued)")
    w = audit["watchlist"]
    if w:
        print(f"Watchlist: {w.get('audited', 0)} audited")
        for key, st in w.get("flows", {}).items():
            print(f"  flow {key}: {st}")
    for note in audit["notes"]:
        print(f"WARNING: {note}")
    for warn in audit["warnings"]:
        print(f"WARNING: EVM audit {warn}")
    if args.email or args.always_email:
        from . import emailer, report_pdf
        out = report_pdf.build_pdf(conn, ROOT_DATA / "defi_risk_report.pdf")
        lines = [f"Scanned: {res['scanned']} tokens",
                 f"Qualified: {len(res['qualified'])} (net new: {len(net_new)})",
                 "Net-new qualifying tokens:"]
        lines += [f"  {r['chain']} {r['token_address']}" for r in net_new[:20]] or ["  none"]
        emailer.send_summary_if_due(
            subject=f"DeFi scan: {len(net_new)} net-new safe pool(s)",
            lines=lines, attachment=out,
            due=args.always_email or len(net_new) > 0)
    if args.json:
        _dump({"scanned": res["scanned"], "qualified": res["qualified"],
               "rejected": res["rejected"], "tally": res["tally"],
               "signals": res["signals"]}, True)
        return 0
    print(f"Scanned {res['scanned']} tokens from DexScreener profiles + boosts "
          f"({args.chains}); filters: LP >= {args.min_lp_usd:,.0f} USD, LP/MCap >= {args.min_lp_mcap}"
          + ("; GoPlus safe-only" if args.safe_only else ""))
    print(f"Qualified: {len(res['qualified'])} (saved to pool_metrics)")
    for r in res["qualified"]:
        print(f"  {r['chain']:5s} {r['token_address']}  LP {r['lp_usd']:>12,.0f}  "
              f"MCap {r['market_cap_usd']:>14,.0f}  LP/MCap {r['lp_to_mcap_ratio']:.4f}  "
              f"top10 {_fmt_pct(r['top10_holder_pct'])}")
    print("Tally:")
    for code, n in sorted(res["tally"].items(), key=lambda kv: (-kv[1], kv[0])):
        print(f"  {code:22s} {n}")
    if res["signals"]:
        print("Rate-limit signals:")
        for code, n in sorted(res["signals"].items()):
            print(f"  {code:22s} {n}")
    if args.show_rejected:
        print(f"Rejected: {len(res['rejected'])}")
        for r in res["rejected"]:
            print(f"  {r['chain']:5s} {r['token_address']}  [{r['code']}] {r['reason']}")
    return 0


def cmd_report(args) -> int:
    from . import report_html
    conn = db.connect()
    out = report_html.build_report(conn, args.out)
    size = out.stat().st_size
    print(f"Wrote {out} ({size:,} bytes)")
    print(f"  audits: {conn.execute('select count(*) from contract_audits').fetchone()[0]}  "
          f"pools: {conn.execute('select count(*) from pool_metrics').fetchone()[0]}  "
          f"flow rows: {conn.execute('select count(*) from tvl_flows').fetchone()[0]}")
    return 0


def cmd_validate(args) -> int:
    from . import validator
    res = validator.run_benchmark()
    if args.json:
        _dump({"families": res["families"], "overall": res["overall"],
               "passed": res["passed"], "acceptance": res["acceptance"],
               "cases": res["cases"].to_dict("records")}, True)
        return 0 if res["passed"] else 1
    print(validator.format_scorecard(res))
    return 0 if res["passed"] else 1


def cmd_shadow(args) -> int:
    from . import shadow
    conn = db.connect()
    new = shadow.snapshot(conn)
    fu = shadow.followup(conn)
    rows = shadow.summary(conn)
    if args.json:
        _dump({"new_entries": new, "followups": fu, "tracked": rows}, True)
        return 0
    print(f"New entry snapshots: {len(new)}   followups recorded: {len(fu)}   tracked: {len(rows)}")
    if not rows:
        print("No qualifying pools to track yet (run discover first).")
        return 0
    print(f"{'token':46s} {'chain':5s} {'entry px':>12s} {'px chg %':>9s} {'LP kept %':>10s} "
          f"{'tax chg':>8s} {'honeypot':>9s} {'n':>3s}")
    for r in rows:
        def f(v, d=2):
            return "n/a" if v is None else f"{v:.{d}f}"
        tax = "n/a" if r["tax_changed"] is None else ("yes" if r["tax_changed"] else "no")
        hp = "n/a" if r["honeypot_changed"] is None else ("yes" if r["honeypot_changed"] else "no")
        print(f"{r['token_address']:46s} {r['chain']:5s} {f(r['entry_price_usd'], 8):>12s} "
              f"{f(r['price_change_pct']):>9s} {f(r['lp_retention_pct'], 1):>10s} "
              f"{tax:>8s} {hp:>9s} {r['followups']:>3d}")
    return 0


def cmd_shadow_summary(args) -> int:
    from . import shadow, validator
    m = shadow.summary_metrics(db.connect())
    if args.json:
        _dump(m, True)
        return 0
    print(validator.format_shadow_summary(m))
    return 0


def cmd_build_pdf(args) -> int:
    from . import emailer, report_pdf
    conn = db.connect()
    out = report_pdf.build_pdf(conn, args.out)
    size = out.stat().st_size
    print(f"Wrote {out} ({size:,} bytes)")
    stats = report_pdf.snapshot_stats(conn)
    print(f"  pools {stats['pools_total']} (qualifying {stats['pools_qualifying']})  "
          f"audits {stats['audits']}  shadow alerts {len(stats['alerts'])}")
    if args.no_email:
        print("Email not sent (--no-email)")
        return 0
    wanted = args.email or args.always_email or emailer.credentials_present()
    if not wanted:
        print("Email not sent (no --email and SMTP credentials not configured)")
        return 0
    launches = [r for r in (report_pdf.radar_items(None) or [])
                if r["source"] == "defillama_protocols"]
    emailer.send_digest(out, stats, launches)
    return 0


def cmd_reset_demo(args) -> int:
    conn = db.connect()
    counts = db.reset_demo(conn, dry_run=args.dry_run)
    verb = "would remove" if args.dry_run else "removed"
    for table, n in counts.items():
        print(f"{verb} {n} row(s) from {table}")
    kept = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
            for t in ("pool_metrics", "contract_audits", "shadow_observations")}
    print("kept: " + ", ".join(f"{t} {n}" for t, n in kept.items()))
    return 0


def cmd_headtohead(args) -> int:
    from . import headtohead
    try:
        labels = headtohead.load_labels(args.labels)
    except (OSError, ValueError) as e:
        print(f"labels error: {e}", file=sys.stderr)
        return 2
    res = headtohead.run_head_to_head(labels)
    if args.json:
        _dump({k: v for k, v in res.items()}, True)
        return 0
    print(headtohead.format_report(res))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="defi_risk", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("audit-contract", help="static security triage of a contract")
    g = a.add_mutually_exclusive_group(required=True)
    g.add_argument("--address")
    g.add_argument("--file")
    a.add_argument("--chain", choices=sorted(contract_auditor.CHAINS))
    a.add_argument("--api-key", default=None, help="defaults to $ETHERSCAN_API_KEY")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_audit)

    f = sub.add_parser("analyze-flows", help="reserve sustainability from deposit/withdraw CSV")
    f.add_argument("--address", required=True, help="protocol address (DB key)")
    f.add_argument("--csv", default=None, help="deposit/withdraw events CSV")
    f.add_argument("--chain", choices=sorted(contract_auditor.CHAINS), default=None,
                   help="decode explorer event logs instead of a CSV")
    f.add_argument("--days", type=float, default=30, help="explorer window in days")
    f.add_argument("--events", default="Deposit,Withdrawal",
                   help="comma-separated: Deposit,Withdrawal,Transfer")
    f.add_argument("--holder", default=None,
                   help="holder address: Transfer in/out is the flow (token contract mode)")
    f.add_argument("--decimals", type=int, default=18)
    f.add_argument("--price-usd", type=float, default=None,
                   help="USD price per token unit (default: DexScreener current price)")
    f.add_argument("--api-key", default=None, help="defaults to $ETHERSCAN_API_KEY")
    f.add_argument("--rpc-url", default=None,
                   help="force JSON-RPC eth_getLogs at this URL (default: BASE_RPC_URL/BSC_RPC_URL/public)")
    f.add_argument("--source", choices=["auto", "explorer", "rpc"], default="auto")
    f.add_argument("--start-reserve", type=float, default=None,
                   help="known reserve at the first day (enables coverage metrics)")
    f.add_argument("--consecutive", type=int, default=3)
    f.add_argument("--coverage-threshold", type=float, default=7.0)
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=cmd_flows)

    c = sub.add_parser("sim-curve", help="constant-product bonding curve simulation")
    c.add_argument("--virtual-quote", type=float, required=True)
    c.add_argument("--virtual-token", type=float, required=True)
    c.add_argument("--real-quote", type=float, default=0.0)
    c.add_argument("--real-token", type=float, default=0.0)
    c.add_argument("--position-usd", type=float, required=True)
    c.add_argument("--multipliers", default="2,5,10")
    c.add_argument("--fee-pct", type=float, default=0.0, help="fee per leg, percent")
    c.add_argument("--token", default=None, help="optional token address for the DB record")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_curve)

    hh = sub.add_parser("headtohead", help="compare scanner vs GoPlus on a labelled contract file")
    hh.add_argument("--labels", required=True, help="JSON list of labelled contracts")
    hh.add_argument("--json", action="store_true")
    hh.set_defaults(func=cmd_headtohead)

    vb = sub.add_parser("validate-benchmark", help="replay known trap patterns through the detectors")
    vb.add_argument("--json", action="store_true")
    vb.set_defaults(func=cmd_validate)

    sh = sub.add_parser("shadow-track", help="snapshot qualifying pools and re-check tracked ones")
    sh.add_argument("--json", action="store_true")
    sh.set_defaults(func=cmd_shadow)

    rd = sub.add_parser("reset-demo", help="remove synthetic sample and demo rows")
    rd.add_argument("--dry-run", action="store_true", help="report counts without deleting")
    rd.set_defaults(func=cmd_reset_demo)

    ss = sub.add_parser("shadow-summary", help="forward efficacy metrics from shadow tracking")
    ss.add_argument("--json", action="store_true")
    ss.set_defaults(func=cmd_shadow_summary)

    pdf = sub.add_parser("build-pdf", help="write a multi-section PDF report")
    pdf.add_argument("--out", default=str(ROOT_DATA / "defi_risk_report.pdf"))
    pdf.add_argument("--email", action="store_true", help="email the PDF digest")
    pdf.add_argument("--always-email", action="store_true", help="email the PDF digest (alias of --email)")
    pdf.add_argument("--no-email", action="store_true", help="never send email, even when configured")
    pdf.set_defaults(func=cmd_build_pdf)

    rp = sub.add_parser("build-report", help="write a self-contained HTML dashboard")
    rp.add_argument("--out", default=str(ROOT_DATA / "defi_risk_report.html"))
    rp.set_defaults(func=cmd_report)

    d = sub.add_parser("discover", help="scan new DexScreener profiles/boosts on Base and Solana")
    d.add_argument("--min-lp-usd", type=float, default=launch_scanner.DEFAULT_MIN_LP_USD)
    d.add_argument("--min-lp-mcap", type=float, default=launch_scanner.DEFAULT_MIN_LP_MCAP)
    d.add_argument("--limit", type=int, default=30, help="max tokens to scan per run")
    d.add_argument("--chains", default="base,solana")
    d.add_argument("--show-rejected", action="store_true")
    d.add_argument("--email", action="store_true",
                   help="email a summary and the PDF when net-new safe pools qualify")
    d.add_argument("--always-email", action="store_true", help="email on every run")
    d.add_argument("--safe-only", action="store_true",
                   help="reject honeypots and sell tax above 10 percent (GoPlus)")
    d.add_argument("--json", action="store_true")
    d.set_defaults(func=cmd_discover)

    q = sub.add_parser("check-pool", help="pool liquidity, holder concentration, LP lock, authority")
    q.add_argument("--token", required=True)
    q.add_argument("--chain", required=True, choices=sorted(launch_scanner.CHAIN_IDS))
    q.add_argument("--holders-json", default=None)
    q.add_argument("--lp-holders-json", default=None)
    q.add_argument("--lockers", default=None, help="comma-separated locker contract addresses")
    q.add_argument("--deploy-block", type=int, default=None)
    q.add_argument("--window", type=int, default=0, help="blocks after deploy counted as cluster")
    q.add_argument("--total-supply", type=float, default=None)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=cmd_pool)
    return p


def main(argv=None) -> int:
    load_env_file()
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
