"""Unit tests for the defi_risk module: static privilege detection, reserve-drain alerts,
bonding-curve inflow and slippage math."""
import math

import pandas as pd
import pytest

from defi_risk import contract_auditor as ca
from defi_risk import curve_modeler as cm
from defi_risk import flow_sustainability as fs
from defi_risk import launch_scanner as ls

# --- static privilege detection ----------------------------------------------
ADMIN_SNIPPET = """
pragma solidity ^0.8.0;
contract Token {
    address public owner;
    uint256 public buyTax;
    bool public tradingEnabled;
    mapping(address => bool) public isBlacklisted;
    function setBuyTax(uint256 t) external onlyOwner { buyTax = t; }
    function setTradingEnabled(bool v) external onlyOwner { tradingEnabled = v; }
    function setBot(address a, bool b) external onlyOwner { isBlacklisted[a] = b; }
    function emergencyWithdraw(address to) external onlyOwner { payable(to).transfer(address(this).balance); }
    function upgradeTo(address impl) external onlyOwner { /* proxy */ }
    function _delegateCall(address t) internal { t.delegatecall(""); }
}
"""

CLEAN_SNIPPET = """
pragma solidity ^0.8.0;
contract Plain {
    mapping(address => uint256) balances;
    function transfer(address to, uint256 amt) external returns (bool) {
        balances[msg.sender] -= amt; balances[to] += amt; return true;
    }
}
"""


def test_admin_controls_detected():
    rep = ca.analyse_source(ADMIN_SNIPPET)
    privs = rep["admin_privileges"]
    assert "setBuyTax" in privs["mutable_fees"]
    assert "setTradingEnabled" in privs["pause_switch"] or "pause_switch" in privs
    assert "setBot" in privs["address_restrictions"]
    assert "emergencyWithdraw" in privs["admin_vault_sweep"]
    assert "upgradeTo" in privs["upgradeable_proxy"]
    assert privs["owner_gated_functions"] >= 4
    assert rep["risk_score"] > 50


def test_clean_contract_has_no_admin_flags():
    rep = ca.analyse_source(CLEAN_SNIPPET)
    assert rep["admin_privileges"] == {}
    assert rep["yield_mechanism"] == "none_detected"
    assert rep["risk_score"] == 0


def test_commented_out_code_is_ignored():
    src = "contract X { // function setFee(uint f) external {}\n /* function pause() {} */ }"
    assert ca.analyse_source(src)["admin_privileges"] == {}


def test_yield_classification_unbacked_vs_external_vs_mixed():
    unbacked = "function payout() { payable(msg.sender).transfer(address(this).balance / 10); }"
    external = "function go() { router.swapExactTokensForETH(a,b,c,d,e); }"
    mixed = unbacked + external
    assert ca.classify_yield(unbacked) == "unbacked_internal_balance_payout"
    assert ca.classify_yield(external) == "external_protocol_routing"
    assert ca.classify_yield(mixed) == "mixed_external_and_internal_balance_payout"


def test_unverified_penalty_and_score_cap():
    s_verified = ca.risk_score("none_detected", {}, True)
    s_unverified = ca.risk_score("none_detected", {}, False)
    assert s_unverified - s_verified == 10
    big = {k: ["x"] for k in ca.WEIGHTS}
    assert ca.risk_score("unbacked_internal_balance_payout", big, False) == 100


# --- reserve drain / flow alerts -----------------------------------------------
def _series(inflows, outflows, start="2026-01-01"):
    days = pd.date_range(start, periods=len(inflows), freq="D", tz="UTC")
    rows = []
    for d, i, o in zip(days, inflows, outflows):
        if i:
            rows.append({"timestamp": d + pd.Timedelta(hours=12), "direction": "deposit", "amount_usd": i})
        if o:
            rows.append({"timestamp": d + pd.Timedelta(hours=13), "direction": "withdraw", "amount_usd": o})
    return pd.DataFrame(rows)


def test_healthy_protocol_has_no_drain_alert():
    res = fs.analyse(_series([100] * 14, [50] * 14))
    assert res["alerts"] == []
    assert res["latest_velocity_7d"] > 0


def test_drain_triggers_ratio_and_velocity_alerts():
    res = fs.analyse(_series([100] * 7 + [10] * 7, [50] * 7 + [300] * 7), consecutive=3)
    codes = {a["alert"] for a in res["alerts"]}
    assert "RATIO_ABOVE_1" in codes
    assert "VELOCITY_NEG" in codes


def test_ratio_alert_needs_consecutive_days():
    # outflow exceeds inflow on only two consecutive days -> no alert with consecutive=3
    res = fs.analyse(_series([100] * 5 + [10, 10] + [100] * 5, [50] * 5 + [50, 50] + [50] * 5),
                     consecutive=3)
    assert not any(a["alert"] == "RATIO_ABOVE_1" for a in res["alerts"])


def test_bad_direction_rejected():
    df = pd.DataFrame({"timestamp": ["2026-01-01T00:00:00Z"], "direction": ["swap"], "amount_usd": [1]})
    with pytest.raises(ValueError):
        fs.load_events(df)


def test_coverage_low_alert_and_daily_reindex():
    ev = _series([0, 0, 0, 0, 0, 0, 0, 0], [500] * 8)
    daily = fs.daily_flows(fs.load_events(ev), start_reserve=100.0)
    assert len(daily) == 8
    assert daily["coverage_days"].iloc[-1] < 7


# --- bonding curve / AMM math --------------------------------------------------
CURVE = cm.Curve(virtual_quote=30_000, virtual_token=1_000_000_000)


def test_spot_price_and_k():
    assert CURVE.price == pytest.approx(3e-5)
    assert CURVE.k == pytest.approx(3e13)


def test_required_inflow_matches_closed_form():
    # y' = sqrt(k * target), inflow = y' - Y
    k, p0, Y = CURVE.k, CURVE.price, CURVE.Y
    for m in (2, 5, 10):
        expected = math.sqrt(k * m * p0) - Y
        assert cm.required_inflow_for_multiplier(CURVE, m) == pytest.approx(expected, rel=1e-12)
    assert cm.required_inflow_for_multiplier(CURVE, 2) == pytest.approx(12_426.4068, rel=1e-6)


def test_inflow_is_monotonic_in_multiplier():
    vals = [cm.required_inflow_for_multiplier(CURVE, m) for m in (2, 5, 10)]
    assert vals == sorted(vals) and vals[0] > 0


def test_post_inflow_price_hits_target():
    inflow = cm.required_inflow_for_multiplier(CURVE, 5)
    after = cm.Curve(virtual_quote=CURVE.Y + inflow, virtual_token=CURVE.k / (CURVE.Y + inflow))
    assert after.price == pytest.approx(5 * CURVE.price, rel=1e-12)


def test_exit_slippage_positive_and_grows_with_size():
    s_small = cm.exit_slippage_pct(CURVE, 100)
    s_big = cm.exit_slippage_pct(CURVE, 10_000)
    assert 0 < s_small < s_big
    # sell proceeds for position X: exact constant-product result
    tokens = 1000 / CURVE.price
    proceeds = CURVE.Y - CURVE.k / (CURVE.X + tokens)
    assert cm.exit_slippage_pct(CURVE, 1000) == pytest.approx((1 - proceeds / 1000) * 100)


def test_entry_impact_and_round_trip():
    assert cm.entry_impact_pct(CURVE, 1000) > 0
    assert cm.round_trip_slippage_pct(CURVE, 1000) == pytest.approx(0.0, abs=1e-9)
    assert cm.round_trip_slippage_pct(CURVE, 1000, fee_pct=1.0) == pytest.approx(1.99, rel=1e-6)


def test_amm_price_and_depth_ratio():
    assert cm.amm_price(50_000, 1_000) == pytest.approx(50.0)
    assert cm.lp_to_mcap_ratio(2_000_000, 40_000_000) == pytest.approx(0.05)
    with pytest.raises(ValueError):
        cm.amm_price(0, 1)


def test_invalid_curve_inputs():
    with pytest.raises(ValueError):
        cm.Curve(virtual_quote=0, virtual_token=1)
    with pytest.raises(ValueError):
        cm.required_inflow_for_multiplier(CURVE, 1.0)


# --- launch scanner pure metrics -----------------------------------------------
def test_top10_excludes_burn_addresses():
    holders = [{"address": "0x000000000000000000000000000000000000dead", "balance": 9000}] + \
              [{"address": f"w{i}", "balance": 100} for i in range(10)]
    assert ls.top10_holder_pct(holders, 10_000) == pytest.approx(10.0)


def test_deployment_cluster_share():
    holders = [{"address": "a", "balance": 300, "first_block": 1000},
               {"address": "b", "balance": 200, "first_block": 1001},
               {"address": "c", "balance": 500, "first_block": 5000}]
    assert ls.initial_block_cluster_pct(holders, 1000, 1000, window=1) == pytest.approx(50.0)
    assert ls.initial_block_cluster_pct([{"address": "a", "balance": 1}], 1000, 10) is None


def test_lp_locked_share():
    lp = [{"address": "0x000000000000000000000000000000000000dead", "balance": 60},
          {"address": "0xLocker", "balance": 20},
          {"address": "user", "balance": 20}]
    assert ls.lp_locked_pct(lp, lockers={"0xlocker"}) == pytest.approx(80.0)
