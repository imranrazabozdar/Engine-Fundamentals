"""Historical trap replay benchmark.

A small, hand-written suite of realistic contract snippets, flow series, and pool configs.
Positives are known trap patterns. Negatives are legitimate controls, including some that
look risky on purpose (for example a capped fee, or an OpenZeppelin-style pausable token).

Decision rules are fixed before the run and are not tuned to the results:
  contract  flagged when risk_score >= CONTRACT_THRESHOLD
  flow      flagged when the analysis raises any RATIO_ABOVE_1 or VELOCITY_NEG alert
  pool      flagged when launch_scanner.reject_code(..., safe_only=True) is not None

This is a sanity benchmark, not a validation study. It has few cases, and the cases were
written by the same author as the detectors. Real performance needs labelled data from
actual incidents.
"""
from __future__ import annotations

import pandas as pd

from . import contract_auditor as ca
from . import flow_sustainability as fs
from . import launch_scanner as ls

CONTRACT_THRESHOLD = 15
ACCEPTANCE = {"recall": 0.80, "precision": 0.80, "fpr": 0.20}

# ---- contracts ---------------------------------------------------------------------
CONTRACTS = [
    ("ponzi_unbacked_payout", 1, """
        contract YieldVault { address owner; uint256 fee;
          function setFee(uint256 f) external onlyOwner { fee = f; }
          function distribute() external {
            uint256 share = address(this).balance / 100;
            payable(msg.sender).transfer(share);
          } modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("sell_tax_99_percent", 1, """
        contract TaxToken { address owner; uint256 public sellTax;
          function setSellTax(uint256 t) external onlyOwner { sellTax = t; }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("pause_locks_transfers", 1, """
        contract LockToken { bool paused; address owner;
          function pause() external onlyOwner { paused = true; }
          function _transfer(address a, address b, uint256 v) internal { require(!paused); }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("blacklist_trap", 1, """
        contract TrapToken { mapping(address => bool) public isBlacklisted; address owner;
          function setBot(address a, bool b) external onlyOwner { isBlacklisted[a] = b; }
          function _transfer(address a, address b, uint256 v) internal {
            require(!isBlacklisted[a]); }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("delegatecall_proxy_upgrade", 1, """
        contract Proxy { address owner; address impl;
          function upgradeTo(address n) external onlyOwner { impl = n; }
          fallback() external payable { (bool ok,) = impl.delegatecall(msg.data); }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("emergency_sweep_user_funds", 1, """
        contract Vault { address owner;
          function emergencyWithdraw(address to) external onlyOwner {
            payable(to).transfer(address(this).balance); }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("plain_erc20", 0, """
        contract Plain { mapping(address => uint256) bal;
          function transfer(address to, uint256 v) external returns (bool) {
            bal[msg.sender] -= v; bal[to] += v; return true; } }"""),
    ("erc20_with_mint_only_owner", 0, """
        contract Minted { address owner; mapping(address => uint256) bal;
          function mint(address to, uint256 v) external onlyOwner { bal[to] += v; }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("staking_via_external_router", 0, """
        contract Zap { IUniswapV2Router router;
          function zapIn(uint256 a) external {
            router.swapExactTokensForTokens(a, 0, path, msg.sender, block.timestamp); }
          function stake(uint256 a) external { IStaking(pool).stake(a); } }"""),
    ("lending_vault_external", 0, """
        contract LendVault { ILendingPool lendingPool;
          function deposit(uint256 a) external { lendingPool.supplyTo(a); } }"""),
    ("openzeppelin_pausable", 0, """
        contract PausableToken { bool private _paused; address owner;
          function pause() external onlyOwner { _paused = true; }
          function unpause() external onlyOwner { _paused = false; }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
    ("capped_fee_control", 0, """
        contract CappedFee { uint256 public constant MAX_FEE = 500; uint256 fee; address owner;
          function setFee(uint256 f) external onlyOwner { require(f <= MAX_FEE); fee = f; }
          modifier onlyOwner() { require(msg.sender == owner); _; } }"""),
]

# ---- flows (daily inflow, daily outflow) -------------------------------------------
def _flow(days_in, days_out):
    days = pd.date_range("2026-01-01", periods=len(days_in), freq="D", tz="UTC")
    rows = []
    for d, i, o in zip(days, days_in, days_out):
        if i:
            rows.append({"timestamp": d + pd.Timedelta(hours=10), "direction": "deposit", "amount_usd": i})
        if o:
            rows.append({"timestamp": d + pd.Timedelta(hours=15), "direction": "withdraw", "amount_usd": o})
    return pd.DataFrame(rows)


FLOWS = [
    ("sustained_drain", 1, _flow([100] * 6 + [10] * 8, [50] * 6 + [300] * 8)),
    ("healthy_growth", 0, _flow([100] * 14, [40] * 14)),
    ("one_day_outflow_spike", 0, _flow([100] * 6 + [100] * 1 + [100] * 7,
                                       [50] * 6 + [400] + [50] * 7)),
    ("slow_bleed_5pct", 1, _flow([100] * 14, [105] * 14)),
    ("deposits_stop_withdrawals_continue", 1, _flow([200] * 5 + [0] * 9, [20] * 5 + [120] * 9)),
]

# ---- pools -------------------------------------------------------------------------
POOLS = [
    ("thin_lp_trap", 1, {"lp_usd": 5_000, "market_cap_usd": 400_000, "lp_to_mcap_ratio": 0.0125,
                         "is_honeypot": 0, "sell_tax_pct": 2.0}),
    ("honeypot_flag", 1, {"lp_usd": 120_000, "market_cap_usd": 900_000, "lp_to_mcap_ratio": 0.13,
                          "is_honeypot": 1, "sell_tax_pct": 0.0}),
    ("sell_tax_99_percent", 1, {"lp_usd": 90_000, "market_cap_usd": 600_000, "lp_to_mcap_ratio": 0.15,
                                "is_honeypot": 0, "sell_tax_pct": 99.0}),
    ("no_pair_data", 1, {"lp_usd": None, "market_cap_usd": None, "lp_to_mcap_ratio": None,
                         "is_honeypot": None, "sell_tax_pct": None}),
    ("lp_tiny_vs_mcap", 1, {"lp_usd": 60_000, "market_cap_usd": 20_000_000, "lp_to_mcap_ratio": 0.003,
                            "is_honeypot": 0, "sell_tax_pct": 1.0}),
    ("healthy_pool", 0, {"lp_usd": 200_000, "market_cap_usd": 1_000_000, "lp_to_mcap_ratio": 0.2,
                         "is_honeypot": 0, "sell_tax_pct": 1.0}),
    ("moderate_tax_pool", 0, {"lp_usd": 80_000, "market_cap_usd": 500_000, "lp_to_mcap_ratio": 0.16,
                              "is_honeypot": 0, "sell_tax_pct": 5.0}),
    ("mintable_but_liquid", 0, {"lp_usd": 50_000, "market_cap_usd": 400_000, "lp_to_mcap_ratio": 0.125,
                                "is_honeypot": 0, "sell_tax_pct": 0.0, "is_mintable": 1}),
]


# ---- scoring -----------------------------------------------------------------------
def _confusion(pairs):
    pairs = list(pairs)
    tp = sum(1 for y, p in pairs if y and p)
    fp = sum(1 for y, p in pairs if not y and p)
    tn = sum(1 for y, p in pairs if not y and not p)
    fn = sum(1 for y, p in pairs if y and not p)
    return tp, fp, tn, fn


def _metrics(tp, fp, tn, fn):
    def ratio(a, b):
        return a / b if b else float("nan")
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn,
            "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
            "fpr": ratio(fp, fp + tn)}


def run_benchmark() -> dict:
    """Run every case through the detectors. Returns per-family and overall metrics."""
    rows = []
    for name, label, src in CONTRACTS:
        rep = ca.analyse_source(src, name=name)
        pred = rep["risk_score"] >= CONTRACT_THRESHOLD
        rows.append({"family": "contract", "case": name, "label": label,
                     "predicted": int(pred), "detail": f"score {rep['risk_score']:.0f}, "
                     f"{rep['yield_mechanism']}"})
    for name, label, series in FLOWS:
        res = fs.analyse(series)
        codes = {a["alert"] for a in res["alerts"]}
        pred = bool(codes & {"RATIO_ABOVE_1", "VELOCITY_NEG"})
        rows.append({"family": "flow", "case": name, "label": label,
                     "predicted": int(pred), "detail": ",".join(sorted(codes)) or "no alerts"})
    for name, label, rec in POOLS:
        full = {"token_address": name, "chain": "base", **rec}
        code = ls.reject_code(full, safe_only=True)
        rows.append({"family": "pool", "case": name, "label": label,
                     "predicted": int(code is not None), "detail": code or "passes"})
    df = pd.DataFrame(rows)
    out = {"cases": df, "families": {}, "overall": None}
    for fam, g in df.groupby("family"):
        out["families"][fam] = _metrics(*_confusion(zip(g["label"], g["predicted"])))
    out["overall"] = _metrics(*_confusion(zip(df["label"], df["predicted"])))
    out["acceptance"] = ACCEPTANCE
    o = out["overall"]
    out["passed"] = bool(o["recall"] >= ACCEPTANCE["recall"]
                         and o["precision"] >= ACCEPTANCE["precision"]
                         and o["fpr"] <= ACCEPTANCE["fpr"])
    return out


def format_scorecard(res: dict) -> str:
    lines = ["Historical trap replay benchmark",
             f"  contract threshold: score >= {CONTRACT_THRESHOLD}",
             "", f"{'family':10s} {'TP':>3s} {'FP':>3s} {'TN':>3s} {'FN':>3s}"
             f" {'precision':>10s} {'recall':>8s} {'FPR':>7s}"]
    for fam, m in list(res["families"].items()) + [("overall", res["overall"])]:
        lines.append(f"{fam:10s} {m['tp']:>3d} {m['fp']:>3d} {m['tn']:>3d} {m['fn']:>3d}"
                     f" {m['precision']:>10.2f} {m['recall']:>8.2f} {m['fpr']:>7.2f}")
    lines.append("")
    lines.append("misses and false alarms:")
    df = res["cases"]
    bad = df[df["label"] != df["predicted"]]
    if bad.empty:
        lines.append("  none")
    for r in bad.itertuples(index=False):
        kind = "missed trap" if r.label == 1 else "false alarm"
        lines.append(f"  {r.family:8s} {r.case:36s} {kind:12s} ({r.detail})")
    a = res["acceptance"]
    lines.append("")
    lines.append(f"acceptance: recall >= {a['recall']:.2f}, precision >= {a['precision']:.2f}, "
                 f"FPR <= {a['fpr']:.2f}  ->  {'PASS' if res['passed'] else 'FAIL'}")
    return "\n".join(lines)


def format_shadow_summary(m: dict) -> str:
    def f(v, suffix="%"):
        return "n/a" if v is None else f"{v:.1f}{suffix}"
    return "\n".join([
        "Shadow tracker summary",
        f"  tracked pools       : {m['tracked_pools']}",
        f"  followed / pending  : {m['followed_pools']} / {m['pending_pools']}",
        f"  active (LP >= 50%)  : {f(m['active_pct'])}",
        f"  rugged / drained    : {f(m['rugged_pct'])}",
        f"  median price return : {f(m['median_return_pct'])}",
        f"  mean price return   : {f(m['mean_return_pct'])}",
        f"  honeypot/tax flips  : {m['flip_pools']} pool(s)",
    ])
