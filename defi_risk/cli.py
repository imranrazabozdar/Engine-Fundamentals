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
import sys

from . import contract_auditor, curve_modeler, db, flow_sustainability, launch_scanner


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


def cmd_flows(args) -> int:
    try:
        res = flow_sustainability.analyse(args.csv, args.start_reserve, args.consecutive,
                                          args.coverage_threshold)
    except (ValueError, OSError) as e:
        print(f"flow analysis failed: {e}", file=sys.stderr)
        return 2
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
    for n in rec["notes"]:
        print(f"note: {n}")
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
    f.add_argument("--csv", required=True)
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
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
