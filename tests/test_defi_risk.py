"""Unit tests for the defi_risk module: static privilege detection, reserve-drain alerts,
bonding-curve inflow and slippage math."""
import math
import os
from pathlib import Path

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


# --- EVM log decoding ------------------------------------------------------------
def _topic(addr: str) -> str:
    return "0x" + "0" * 24 + addr.lower().replace("0x", "")


def _word(n: int) -> str:
    return "0x" + format(n, "064x")


def test_keccak_known_vectors():
    assert ca.keccak256(b"").hex() == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"
    assert ca.TRANSFER_TOPIC == "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"
    assert ca.DEPOSIT_TOPIC == "0xe1fffcc4923d04b559f4d29a8bfc6cda04eb5b0d3c460751c2402c5c5cc9109c"
    assert ca.WITHDRAWAL_TOPIC == "0x7fcf532c15f0a6db0bd6d0e038bea71d30d808c7d98cb3bf7268a95bf5081b65"


def test_decode_transfer_log():
    alice, bob = "0x" + "aa" * 20, "0x" + "bb" * 20
    log = {"topics": [ca.TRANSFER_TOPIC, _topic(alice), _topic(bob)],
           "data": _word(5 * 10**6), "timeStamp": "0x63000000", "blockNumber": "0x10"}
    d = ca.decode_log(log)
    assert d["kind"] == "Transfer"
    assert d["src"] == alice and d["dst"] == bob
    assert d["amount_raw"] == 5 * 10**6
    assert d["timestamp"] == 0x63000000 and d["block"] == 16


def test_decode_deposit_and_withdrawal():
    user = "0x" + "cc" * 20
    dep = ca.decode_log({"topics": [ca.DEPOSIT_TOPIC, _topic(user)], "data": _word(10**18),
                         "timeStamp": "0x1"})
    wd = ca.decode_log({"topics": [ca.WITHDRAWAL_TOPIC, _topic(user)], "data": _word(2 * 10**18),
                        "timeStamp": "0x2"})
    assert dep["kind"] == "Deposit" and dep["dst"] == user and dep["amount_raw"] == 10**18
    assert wd["kind"] == "Withdrawal" and wd["src"] == user and wd["amount_raw"] == 2 * 10**18


def test_decode_ignores_unknown_and_malformed_logs():
    assert ca.decode_log({"topics": ["0x" + "11" * 32], "data": _word(1)}) is None
    assert ca.decode_log({"topics": [], "data": _word(1)}) is None
    assert ca.decode_log({"topics": [ca.TRANSFER_TOPIC, _topic("0x" + "aa" * 20)],
                          "data": _word(1)}) is None  # Transfer needs 3 topics
    assert ca.decode_log({"topics": [ca.DEPOSIT_TOPIC, _topic("0x" + "aa" * 20)],
                          "data": "0x12"}) is None  # data shorter than one word


def test_topic_address_rejects_bad_length():
    with pytest.raises(ValueError):
        ca.topic_address("0xabcd")


# --- logs to flow events --------------------------------------------------------
def _dep(ts, wei, user="0x" + "dd" * 20):
    return {"kind": "Deposit", "src": None, "dst": user, "amount_raw": wei,
            "timestamp": ts, "block": 1, "tx": None}


def _wd(ts, wei, user="0x" + "dd" * 20):
    return {"kind": "Withdrawal", "src": user, "dst": None, "amount_raw": wei,
            "timestamp": ts, "block": 1, "tx": None}


def test_contract_mode_maps_deposit_and_withdrawal_with_decimals_and_price():
    day = 1_767_225_600  # 2026-01-01 00:00 UTC
    ev = fs.events_from_logs([_dep(day, 2 * 10**18), _wd(day + 60, 10**18)], price_usd=3000.0)
    assert list(ev["direction"]) == ["deposit", "withdraw"]
    assert ev["amount_usd"].tolist() == pytest.approx([6000.0, 3000.0])


def test_holder_mode_uses_transfer_direction():
    holder = "0x" + "ee" * 20
    other = "0x" + "ff" * 20
    day = 1_767_225_600
    logs = [
        {"kind": "Transfer", "src": other, "dst": holder, "amount_raw": 10**6, "timestamp": day},
        {"kind": "Transfer", "src": holder, "dst": other, "amount_raw": 4 * 10**6, "timestamp": day},
        {"kind": "Transfer", "src": other, "dst": "0x" + "99" * 20, "amount_raw": 10**6,
         "timestamp": day},  # not involving the holder: ignored
    ]
    ev = fs.events_from_logs(logs, price_usd=1.0, decimals=6, mode="holder", holder=holder)
    assert list(ev["direction"]) == ["deposit", "withdraw"]
    assert ev["amount_usd"].tolist() == pytest.approx([1.0, 4.0])


def test_flow_events_validation():
    with pytest.raises(ValueError):
        fs.events_from_logs([], price_usd=0)
    with pytest.raises(ValueError):
        fs.events_from_logs([], price_usd=1, mode="holder")
    with pytest.raises(ValueError):
        fs.events_from_logs([], price_usd=1, mode="nope")


def test_explorer_logs_feed_drain_analysis():
    day = 1_767_225_600
    decoded = []
    for d in range(10):
        ts = day + d * 86400
        n_in, n_out = (5, 1) if d < 5 else (1, 6)
        decoded += [_dep(ts, n_in * 10**18)] + [_wd(ts + 3600, n_out * 10**18)]
    ev = fs.events_from_logs(decoded, price_usd=1000.0)
    res = fs.analyse_events(ev, start_reserve=50_000.0)
    assert any(a["alert"] == "RATIO_ABOVE_1" for a in res["alerts"])
    assert res["days"] == 10


# --- discovery filters and feed parsing -------------------------------------------
def test_passes_filters_boundaries():
    lp = ls.DEFAULT_MIN_LP_USD
    assert ls.passes_filters({"lp_usd": lp, "lp_to_mcap_ratio": 0.05}) == (True, "ok")
    assert not ls.passes_filters({"lp_usd": lp - 1, "lp_to_mcap_ratio": 0.5})[0]
    assert not ls.passes_filters({"lp_usd": 50_000, "lp_to_mcap_ratio": 0.0499})[0]
    assert not ls.passes_filters({"lp_usd": 50_000, "lp_to_mcap_ratio": None})[0]
    assert not ls.passes_filters({"lp_usd": None, "lp_to_mcap_ratio": 0.5})[0]


def test_passes_filters_custom_thresholds():
    rec = {"lp_usd": 8_000, "lp_to_mcap_ratio": 0.2}
    assert ls.passes_filters(rec, min_lp_usd=5_000)[0]
    assert not ls.passes_filters(rec, min_lp_usd=10_000)[0]


def test_candidates_from_feeds_dedupes_and_filters_chains():
    profiles = [{"chainId": "base", "tokenAddress": "0xABCD"},
                {"chainId": "bsc", "tokenAddress": "0x1111"},
                {"chainId": "solana", "tokenAddress": "SoLMint1"}]
    boosts = [{"chainId": "base", "tokenAddress": "0xabcd"},
              {"chainId": "solana", "tokenAddress": "SoLMint1"}]
    got = ls.candidates_from_feeds(profiles, boosts)
    assert got == [("base", "0xabcd"), ("sol", "SoLMint1")]


def test_discover_applies_filters_with_injected_scanner():
    feeds_p = [{"chainId": "base", "tokenAddress": "0xgood"}, {"chainId": "base", "tokenAddress": "0xsmall"}]
    recs = {"0xgood": {"token_address": "0xgood", "chain": "base", "lp_usd": 40_000,
                       "lp_to_mcap_ratio": 0.2},
            "0xsmall": {"token_address": "0xsmall", "chain": "base", "lp_usd": 2_000,
                        "lp_to_mcap_ratio": 0.9}}
    res = ls.discover(profiles=feeds_p, boosts=[], scan=lambda t, c: recs[t])
    assert [r["token_address"] for r in res["qualified"]] == ["0xgood"]
    assert res["rejected"][0]["token_address"] == "0xsmall"
    assert res["scanned"] == 2


def test_discover_survives_scanner_errors():
    def flaky(t, c):
        raise RuntimeError("rpc 429")
    res = ls.discover(profiles=[{"chainId": "solana", "tokenAddress": "Mint"}], boosts=[], scan=flaky)
    assert res["qualified"] == []
    assert "scan failed" in res["rejected"][0]["reason"]


# --- Solana RPC and holder concentration --------------------------------------------
def test_solana_rpc_url_env_override(monkeypatch):
    monkeypatch.delenv("SOLANA_RPC_URL", raising=False)
    assert ls.solana_rpc_url() == ls.PUBLIC_SOLANA_RPC
    monkeypatch.setenv("SOLANA_RPC_URL", "https://my-rpc.example")
    assert ls.solana_rpc_url() == "https://my-rpc.example"


def test_solana_concentration_uses_largest_accounts_and_supply(monkeypatch):
    calls = []

    def fake_rpc(method, params, rpc_url=None):
        calls.append(method)
        if method == "getTokenSupply":
            return {"value": {"uiAmount": 1000.0, "decimals": 0}}
        if method == "getTokenLargestAccounts":
            return {"value": [{"address": f"a{i}", "uiAmount": 50.0 if i < 10 else 5.0}
                              for i in range(20)]}
        raise AssertionError(method)

    monkeypatch.setattr(ls, "solana_rpc", fake_rpc)
    conc = ls.solana_concentration("Mint")
    assert set(calls) == {"getTokenSupply", "getTokenLargestAccounts"}
    assert conc["top10_holder_pct"] == pytest.approx(50.0)
    assert len(conc["holders"]) == 20


def test_solana_concentration_zero_supply_raises(monkeypatch):
    def fake_rpc(method, params, rpc_url=None):
        if method == "getTokenSupply":
            return {"value": {"uiAmount": 0, "decimals": 0}}
        return {"value": []}
    monkeypatch.setattr(ls, "solana_rpc", fake_rpc)
    with pytest.raises(RuntimeError):
        ls.solana_concentration("Mint")


# --- .env auto-loading --------------------------------------------------------------
def test_load_env_file_sets_missing_keys_only(tmp_path, monkeypatch):
    from defi_risk import cli

    env = tmp_path / ".env"
    env.write_text(
        "# comment line\n"
        "\n"
        "ETHERSCAN_API_KEY=test-key-123\n"
        'QUOTED="hello world"\n'
        "export SINGLE='abc'\n"
        "ALREADY_SET=from-file\n"
        "not a valid line\n",
        encoding="utf-8")
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)
    monkeypatch.delenv("QUOTED", raising=False)
    monkeypatch.delenv("SINGLE", raising=False)
    monkeypatch.setenv("ALREADY_SET", "from-shell")

    n = cli.load_env_file(env)

    assert n == 3
    assert os.environ["ETHERSCAN_API_KEY"] == "test-key-123"
    assert os.environ["QUOTED"] == "hello world"
    assert os.environ["SINGLE"] == "abc"
    assert os.environ["ALREADY_SET"] == "from-shell"  # existing values win
    assert cli.load_env_file(env) == 0  # idempotent


def test_load_env_file_missing_file_is_noop(tmp_path):
    from defi_risk import cli

    assert cli.load_env_file(tmp_path / "nope.env") == 0


def test_repo_env_is_gitignored():
    root = Path(__file__).resolve().parents[1]
    gi = (root / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ".env" in [line.strip() for line in gi]
