"""Unit tests for the defi_risk module: static privilege detection, reserve-drain alerts,
bonding-curve inflow and slippage math."""
import json
import math
import os
from pathlib import Path

import pandas as pd
import requests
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


# --- GoPlus parsing ---------------------------------------------------------------
class _FakeResp:
    def __init__(self, payload, status=200):
        self._p = payload
        self.status_code = status

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def test_parse_goplus_evm_converts_fractions_and_flags():
    entry = {"is_honeypot": "1", "buy_tax": "0.05", "sell_tax": "0.12", "is_mintable": "0",
             "is_proxy": "1", "lp_holders": [{"percent": "0.6", "is_locked": 1},
                                             {"percent": "0.4", "is_locked": 0}]}
    out = ls.parse_goplus_evm(entry)
    assert out["is_honeypot"] == 1 and out["is_mintable"] == 0 and out["is_proxy"] == 1
    assert out["buy_tax_pct"] == pytest.approx(5.0)
    assert out["sell_tax_pct"] == pytest.approx(12.0)
    assert out["lp_locked_pct"] == pytest.approx(60.0)


def test_parse_goplus_missing_fields_are_unknown_not_zero():
    out = ls.parse_goplus_evm({})
    assert out["is_honeypot"] is None and out["sell_tax_pct"] is None and out["lp_locked_pct"] is None


def test_parse_goplus_solana_mintable_status():
    out = ls.parse_goplus_solana({"mintable": {"status": "1"}, "lp_holders": []})
    assert out["is_mintable"] == 1
    assert out["is_honeypot"] is None and out["sell_tax_pct"] is None


def test_goplus_security_public_request_and_parse(monkeypatch):
    monkeypatch.delenv("GOPLUS_APP_KEY", raising=False)
    monkeypatch.delenv("GOPLUS_APP_SECRET", raising=False)
    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"], seen["headers"] = url, headers
        return _FakeResp({"code": 1, "result": {"0xtok": {"is_honeypot": "0", "sell_tax": "0.02"}}})

    monkeypatch.setattr(ls.requests, "get", fake_get)
    out = ls.goplus_security("0xTok", "base")
    assert "token_security/8453" in seen["url"] and "contract_addresses=0xTok" in seen["url"]
    assert seen["headers"] == {}
    assert out["is_honeypot"] == 0 and out["sell_tax_pct"] == pytest.approx(2.0)


def test_goplus_security_solana_endpoint(monkeypatch):
    seen = {}
    monkeypatch.setattr(ls.requests, "get", lambda url, **kw: seen.setdefault("u", url) and
                        _FakeResp({"code": 1, "result": {"M": {"mintable": {"status": "0"}}}}))
    out = ls.goplus_security("M", "sol")
    assert seen["u"].endswith("/solana/token_security?contract_addresses=M")
    assert out["is_mintable"] == 0


def test_goplus_error_code_and_missing_entry(monkeypatch):
    monkeypatch.setattr(ls.requests, "get", lambda url, **kw: _FakeResp({"code": 4029, "message": "rate"}))
    with pytest.raises(RuntimeError):
        ls.goplus_security("0xT", "eth")
    monkeypatch.setattr(ls.requests, "get", lambda url, **kw: _FakeResp({"code": 1, "result": {}}))
    assert ls.goplus_security("0xT", "eth") is None


def test_goplus_unsupported_chain():
    with pytest.raises(ValueError):
        ls.goplus_security("0xT", "polygon")


def test_safe_only_rule():
    assert ls.passes_safe({"sell_tax_pct": 10.0})[0] is True   # boundary: not greater than 10
    assert ls.passes_safe({"sell_tax_pct": 10.5})[0] is False
    assert ls.passes_safe({"is_honeypot": 1, "sell_tax_pct": 0})[0] is False
    assert ls.passes_safe({})[0] is True                       # unknown does not reject


def test_discover_safe_only_rejects_flagged_tokens():
    feeds = [{"chainId": "base", "tokenAddress": "0xgood"}, {"chainId": "base", "tokenAddress": "0xhp"}]
    base = {"lp_usd": 50_000, "lp_to_mcap_ratio": 0.2, "chain": "base"}
    recs = {"0xgood": {**base, "token_address": "0xgood", "sell_tax_pct": 1.0, "is_honeypot": 0},
            "0xhp": {**base, "token_address": "0xhp", "sell_tax_pct": 2.0, "is_honeypot": 1}}
    res = ls.discover(profiles=feeds, boosts=[], scan=lambda t, c: recs[t], safe_only=True)
    assert [r["token_address"] for r in res["qualified"]] == ["0xgood"]
    res_all = ls.discover(profiles=feeds, boosts=[], scan=lambda t, c: recs[t], safe_only=False)
    assert len(res_all["qualified"]) == 2


# --- JSON-RPC log chunking ---------------------------------------------------------
def _fake_rpc(latest=100_000, max_span=None, log_every=None):
    calls = []

    def call(url, method, params):
        if method == "eth_blockNumber":
            return hex(latest)
        if method == "eth_getBlockByNumber":
            return {"timestamp": hex(1_700_000_000 + int(params[0], 16))}
        if method == "eth_getLogs":
            f = params[0]
            lo, hi = int(f["fromBlock"], 16), int(f["toBlock"], 16)
            calls.append((lo, hi, f["topics"][0]))
            if max_span is not None and hi - lo + 1 > max_span:
                raise RuntimeError("rpc eth_getLogs: block range too large")
            out = []
            if log_every:
                for bn in range(lo, hi + 1):
                    if bn % log_every == 0:
                        out.append({"topics": [f["topics"][0], "0x" + "0" * 24 + "ab" * 20],
                                    "data": "0x" + format(10**18, "064x"),
                                    "blockNumber": hex(bn), "transactionHash": "0x1"})
            return out
        raise AssertionError(method)

    return call, calls


def test_fetch_logs_rpc_covers_range_without_gaps():
    call, calls = _fake_rpc(latest=100_000)
    ca.fetch_logs_rpc("0xprot", "base", days=0.1, topics=("Deposit",), rpc_url="http://x",
                      chunk_blocks=100, call=call, batch=None)
    spans = sorted((lo, hi) for lo, hi, _ in calls)
    assert spans[0][0] == 100_000 - int(0.1 * 43200)
    assert spans[-1][1] == 100_000
    for (a_lo, a_hi), (b_lo, b_hi) in zip(spans, spans[1:]):
        assert b_lo == a_hi + 1          # contiguous, no overlap
    assert all(hi - lo + 1 <= 100 for lo, hi in spans)


def test_fetch_logs_rpc_halves_ranges_on_range_error_and_finishes():
    call, calls = _fake_rpc(latest=10_000, max_span=200)
    logs = ca.fetch_logs_rpc("0xprot", "eth", days=0.05, topics=("Withdrawal",),
                             rpc_url="http://x", chunk_blocks=2000, call=call, batch=None)
    ok = [(lo, hi) for lo, hi, _ in calls]
    assert max(hi - lo + 1 for lo, hi in ok) <= 2000
    assert logs == []  # no matching events in this fake chain
    assert any(hi - lo + 1 <= 200 for lo, hi in ok)


def test_fetch_logs_rpc_attaches_block_timestamps_and_decodes():
    call, _ = _fake_rpc(latest=5_000, log_every=500)
    raw = ca.fetch_logs_rpc("0xprot", "bsc", days=0.02, topics=("Deposit",),
                            rpc_url="http://x", chunk_blocks=10_000, call=call, batch=None)
    assert raw, "expected some synthetic deposits"
    decoded = ca.decode_logs(raw)
    assert all(d["kind"] == "Deposit" for d in decoded)
    assert all(d["timestamp"] >= 1_700_000_000 for d in decoded)


def test_rpc_url_precedence(monkeypatch):
    monkeypatch.delenv("BASE_RPC_URL", raising=False)
    assert ca.rpc_url_for("base") == ca.PUBLIC_RPC["base"]
    monkeypatch.setenv("BASE_RPC_URL", "https://my-base.example")
    assert ca.rpc_url_for("base") == "https://my-base.example"
    assert ca.rpc_url_for("base", "https://override") == "https://override"


def test_fetch_logs_falls_back_to_rpc_on_plan_restriction(monkeypatch):
    def restricted(*a, **kw):
        raise ca.PlanRestricted("Free API access is not supported for this chain")
    monkeypatch.setattr(ca, "fetch_decoded_logs", restricted)
    call, _ = _fake_rpc(latest=1000)
    raw, used = ca.fetch_logs("0xprot", "base", days=0.01, topics=("Deposit",),
                              api_key="k", call=call)
    assert used == "rpc (plan restricted)" and raw == []


def test_fetch_logs_no_key_uses_rpc(monkeypatch):
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)
    call, _ = _fake_rpc(latest=1000)
    _, used = ca.fetch_logs("0xprot", "eth", days=0.01, topics=("Deposit",), call=call)
    assert used == "rpc (no key)"


def test_fetch_logs_explorer_only_raises_without_key(monkeypatch):
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)
    with pytest.raises(RuntimeError):
        ca.fetch_logs("0xprot", "eth", source="explorer")


def test_restriction_detection():
    assert ca.is_plan_restriction("Free API access is not supported for this chain")
    assert not ca.is_plan_restriction("Invalid address format")


# --- DB migration and round-trip -----------------------------------------------------
def test_pool_migration_adds_columns_and_keeps_rows(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE pool_metrics (token_address TEXT NOT NULL, chain TEXT NOT NULL, "
              "pool_type TEXT, lp_usd REAL, market_cap_usd REAL, lp_to_mcap_ratio REAL, "
              "top10_holder_pct REAL, initial_block_cluster_pct REAL, sellable_verified INTEGER, "
              "checked_at INTEGER NOT NULL, PRIMARY KEY (token_address, chain, checked_at))")
    c.execute("INSERT INTO pool_metrics VALUES ('0xold','base','uni',1000,2000,0.5,NULL,NULL,NULL,1)")
    c.commit()
    c.close()
    from defi_risk import db
    conn = db.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(pool_metrics)")}
    assert {"is_honeypot", "buy_tax_pct", "sell_tax_pct", "is_mintable", "is_proxy",
            "lp_locked_pct"} <= cols
    assert conn.execute("SELECT lp_usd FROM pool_metrics").fetchone()[0] == 1000
    assert db.migrate(conn) == []  # idempotent


def test_save_pool_round_trips_goplus_fields(tmp_path):
    from defi_risk import db
    conn = db.connect(tmp_path / "p.db")
    db.save_pool(conn, {"token_address": "0xT", "chain": "base", "lp_usd": 20_000,
                        "lp_to_mcap_ratio": 0.1, "is_honeypot": 0, "sell_tax_pct": 3.5,
                        "buy_tax_pct": 1.0, "is_mintable": 1, "is_proxy": None,
                        "lp_locked_pct": 80.0, "checked_at": 5})
    row = conn.execute("SELECT * FROM pool_metrics WHERE token_address='0xT'").fetchone()
    assert row["is_honeypot"] == 0 and row["sell_tax_pct"] == 3.5
    assert row["is_mintable"] == 1 and row["is_proxy"] is None and row["lp_locked_pct"] == 80.0


# --- HTML report -----------------------------------------------------------------
def _seeded_db(tmp_path):
    from defi_risk import db
    conn = db.connect(tmp_path / "r.db")
    db.save_audit(conn, {"address": "0xA", "chain": "eth", "name": "<script>alert(1)</script>",
                         "is_verified": True, "yield_mechanism": "none_detected", "risk_score": 5,
                         "admin_privileges": {}, "audited_at": 1})
    db.save_audit(conn, {"address": "0xB", "chain": "bsc", "name": "Yielder", "is_verified": False,
                         "yield_mechanism": "unbacked_internal_balance_payout", "risk_score": 72,
                         "admin_privileges": {"mutable_fees": ["setTax"]}, "audited_at": 2})
    db.save_pool(conn, {"token_address": "0xT", "chain": "base", "pool_type": "uniswap",
                        "lp_usd": 40_000, "market_cap_usd": 500_000, "lp_to_mcap_ratio": 0.08,
                        "sell_tax_pct": 15.0, "is_honeypot": 0, "checked_at": 3})
    db.save_flows(conn, "0xP", [
        {"date": "2026-01-01", "daily_inflow": 100, "daily_outflow": 20, "net_flow": 80,
         "cumulative_net": 80, "outflow_inflow_ratio": 0.2},
        {"date": "2026-01-02", "daily_inflow": 10, "daily_outflow": 60, "net_flow": -50,
         "cumulative_net": 30, "outflow_inflow_ratio": 6.0}])
    return conn


def test_html_report_is_self_contained_and_escaped(tmp_path):
    from defi_risk import report_html
    conn = _seeded_db(tmp_path)
    doc = report_html.build_html(conn, generated_at=0)
    assert doc.startswith("<!doctype html>")
    assert "<script>alert(1)</script>" not in doc           # escaped
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc
    assert "http://" not in doc and "https://" not in doc   # no external resources
    assert "<script src=" not in doc and "<link " not in doc
    assert "<svg" in doc and "polyline" in doc              # inline flow chart
    assert 'class="badge high"' in doc                      # score 72 -> high
    assert 'id="q"' in doc and 'id="risk"' in doc           # live filter controls


def test_risk_level_thresholds():
    from defi_risk import report_html as rh
    assert rh.risk_level(0) == "low" and rh.risk_level(19.9) == "low"
    assert rh.risk_level(20) == "med" and rh.risk_level(50) == "med"
    assert rh.risk_level(51) == "high" and rh.risk_level(None) == "med"


def test_build_report_writes_file(tmp_path):
    from defi_risk import report_html
    conn = _seeded_db(tmp_path)
    out = report_html.build_report(conn, tmp_path / "nested" / "report.html")
    assert out.exists() and out.read_text(encoding="utf-8").count("<h2>") == 3


def test_empty_database_report_renders(tmp_path):
    from defi_risk import db, report_html
    conn = db.connect(tmp_path / "empty.db")
    doc = report_html.build_html(conn)
    assert "no audits yet" in doc and "no pool checks yet" in doc and "no flow series" in doc


def test_block_timestamps_use_batched_requests():
    call, _ = _fake_rpc(latest=5_000, log_every=250)
    batches = []

    def fake_batch(url, reqs):
        batches.append(len(reqs))
        return [{"timestamp": hex(1_700_000_000 + int(p[0], 16))} for _, p in reqs]

    raw = ca.fetch_logs_rpc("0xprot", "base", days=0.05, topics=("Deposit",),
                            rpc_url="http://x", chunk_blocks=10_000, call=call, batch=fake_batch)
    assert raw and batches
    assert all(n <= ca.RPC_BATCH_SIZE for n in batches)
    blocks = {int(lg["blockNumber"], 16) for lg in raw}
    assert len(batches) == -(-len(blocks) // ca.RPC_BATCH_SIZE)  # one call per 100 blocks
    assert all(int(lg["timeStamp"], 16) == 1_700_000_000 + int(lg["blockNumber"], 16) for lg in raw)


def test_rpc_batch_reports_item_errors(monkeypatch):
    class R:
        def raise_for_status(self):
            pass

        def json(self):
            return [{"id": 0, "result": "0x1"}, {"id": 1, "error": {"code": -32000, "message": "x"}}]

    monkeypatch.setattr(ca.requests, "post", lambda url, json=None, timeout=None: R())
    with pytest.raises(RuntimeError):
        ca.rpc_batch("http://x", [("eth_blockNumber", []), ("eth_blockNumber", [])])


# --- rejection telemetry ---------------------------------------------------------------
def test_discover_tally_counts_each_rejection_reason():
    feeds = [{"chainId": "base", "tokenAddress": t} for t in
             ("0xok", "0xnopair", "0xlowlp", "0xnomcap", "0xlowratio", "0xboom")]
    recs = {
        "0xok": {"lp_usd": 40_000, "lp_to_mcap_ratio": 0.2},
        "0xnopair": {"lp_usd": None},
        "0xlowlp": {"lp_usd": 1_000, "lp_to_mcap_ratio": 0.5},
        "0xnomcap": {"lp_usd": 40_000, "lp_to_mcap_ratio": None},
        "0xlowratio": {"lp_usd": 40_000, "lp_to_mcap_ratio": 0.01},
    }

    def scan(t, c):
        if t == "0xboom":
            raise RuntimeError("explode")
        return {"token_address": t, "chain": c, **recs[t]}

    res = ls.discover(profiles=feeds, boosts=[], scan=scan)
    assert res["tally"] == {"qualified": 1, "missing_pair_data": 1, "low_lp_usd": 1,
                            "missing_mcap_data": 1, "low_lp_mcap": 1, "scan_error": 1}
    assert res["scanned"] == 6
    codes = {r["token_address"]: r["code"] for r in res["rejected"]}
    assert codes["0xlowlp"] == "low_lp_usd" and codes["0xboom"] == "scan_error"


def test_discover_safe_only_reason_codes_and_rate_limit_signal():
    feeds = [{"chainId": "base", "tokenAddress": t} for t in ("0xhp", "0xtax", "0xrl", "0xok")]
    base = {"lp_usd": 50_000, "lp_to_mcap_ratio": 0.2, "chain": "base"}
    recs = {
        "0xhp": {**base, "is_honeypot": 1, "sell_tax_pct": 0.0, "goplus_status": "ok"},
        "0xtax": {**base, "is_honeypot": 0, "sell_tax_pct": 12.0, "goplus_status": "ok"},
        "0xrl": {**base, "goplus_status": "rate_limited", "rate_limited_services": ["solana_rpc"]},
        "0xok": {**base, "is_honeypot": 0, "sell_tax_pct": 1.0, "goplus_status": "ok"},
    }
    res = ls.discover(profiles=feeds, boosts=[], scan=lambda t, c: {"token_address": t, **recs[t]},
                      safe_only=True)
    assert res["tally"]["goplus_honeypot"] == 1
    assert res["tally"]["goplus_high_tax"] == 1
    assert res["tally"]["goplus_rate_limited"] == 1
    assert res["tally"]["qualified"] == 1
    assert res["signals"]["goplus_rate_limited"] == 1
    assert res["signals"]["solana_rpc_rate_limited"] == 1


def test_discover_signals_recorded_even_when_token_qualifies():
    feeds = [{"chainId": "base", "tokenAddress": "0xq"}]
    rec = {"token_address": "0xq", "lp_usd": 40_000, "lp_to_mcap_ratio": 0.2,
           "goplus_status": "rate_limited"}
    res = ls.discover(profiles=feeds, boosts=[], scan=lambda t, c: rec, safe_only=False)
    assert res["tally"] == {"qualified": 1}
    assert res["signals"] == {"goplus_rate_limited": 1}


# --- HTTP 429 pacing and single retry -----------------------------------------------------
class _Resp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._p = payload if payload is not None else {}

    def json(self):
        return self._p

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code}")


def _no_sleep(monkeypatch):
    waits = []
    monkeypatch.setattr(ls.time, "sleep", lambda s: waits.append(s))
    return waits


def test_solana_rpc_retries_once_on_429_then_succeeds(monkeypatch):
    waits = _no_sleep(monkeypatch)
    seq = [_Resp(429), _Resp(200, {"jsonrpc": "2.0", "result": {"value": 7}, "id": 1})]
    calls = []
    monkeypatch.setattr(ls.requests, "post", lambda url, json=None, timeout=None:
                        (calls.append(url), seq.pop(0))[1])
    assert ls.solana_rpc("getTokenSupply", ["M"], "http://rpc") == {"value": 7}
    assert len(calls) == 2
    assert ls.RETRY_BACKOFF_SECONDS in waits


def test_solana_rpc_gives_up_after_second_429(monkeypatch):
    _no_sleep(monkeypatch)
    calls = []
    monkeypatch.setattr(ls.requests, "post", lambda url, json=None, timeout=None:
                        (calls.append(1), _Resp(429))[1])
    with pytest.raises(ls.RateLimited):
        ls.solana_rpc("getTokenLargestAccounts", ["M"], "http://rpc")
    assert len(calls) == 2  # one request, one retry, no more


def test_json_body_429_error_is_treated_as_rate_limit(monkeypatch):
    _no_sleep(monkeypatch)
    body = {"jsonrpc": "2.0", "error": {"code": 429, "message": "Too many requests"}, "id": 1}
    seq = [_Resp(200, body), _Resp(200, {"result": {"value": 1}})]
    monkeypatch.setattr(ls.requests, "post", lambda url, json=None, timeout=None: seq.pop(0))
    assert ls.solana_rpc("getTokenSupply", ["M"], "http://rpc") == {"value": 1}


def test_goplus_429_retry_and_rate_limited_error(monkeypatch):
    _no_sleep(monkeypatch)
    calls = []
    monkeypatch.setattr(ls.requests, "get", lambda url, headers=None, timeout=None:
                        (calls.append(1), _Resp(429))[1])
    with pytest.raises(ls.RateLimited):
        ls.goplus_security("0xT", "base")
    assert len(calls) == 2


def test_pacing_spaces_consecutive_requests(monkeypatch):
    waits = _no_sleep(monkeypatch)
    now = [100.0]
    monkeypatch.setattr(ls.time, "monotonic", lambda: now[0])
    ls._last_request[0] = 100.0  # request just happened
    ls._pace()
    assert waits and waits[-1] == pytest.approx(ls.PACING_SECONDS)


def test_send_with_retry_returns_non_429_immediately(monkeypatch):
    _no_sleep(monkeypatch)
    out = ls.send_with_retry(lambda: _Resp(200, {"ok": True}))
    assert out.json() == {"ok": True}


# --- benchmark gates -------------------------------------------------------------------
def test_trap_benchmark_meets_acceptance_gates():
    from defi_risk import validator as v
    res = v.run_benchmark()
    o = res["overall"]
    assert o["recall"] >= v.ACCEPTANCE["recall"]
    assert o["precision"] >= v.ACCEPTANCE["precision"]
    assert o["fpr"] <= v.ACCEPTANCE["fpr"]
    assert res["passed"] is True


def test_benchmark_counts_are_consistent_and_cover_every_family():
    from defi_risk import validator as v
    res = v.run_benchmark()
    total = sum(m["tp"] + m["fp"] + m["tn"] + m["fn"] for m in res["families"].values())
    assert total == len(res["cases"]) == res["overall"]["tp"] + res["overall"]["fp"] + \
        res["overall"]["tn"] + res["overall"]["fn"]
    assert set(res["families"]) == {"contract", "flow", "pool"}
    assert all(m["tp"] + m["fn"] > 0 and m["tn"] + m["fp"] > 0 for m in res["families"].values())


def test_benchmark_known_errors_are_reported_not_hidden():
    from defi_risk import validator as v
    res = v.run_benchmark()
    bad = res["cases"][res["cases"]["label"] != res["cases"]["predicted"]]
    # After tuning: the pause-only trap is caught, the capped fee is not flagged, and the
    # OpenZeppelin-style pausable token is a known false alarm (pause weight is now 15).
    assert set(bad["case"]) == {"openzeppelin_pausable"}
    assert "missed trap" not in v.format_scorecard(res)
    assert "false alarm" in v.format_scorecard(res)


# --- shadow tracker -----------------------------------------------------------------------
def _pool(conn, token, lp, sell=2.0, hp=0, mcap=1_000_000, ts=1):
    from defi_risk import db
    db.save_pool(conn, {"token_address": token, "chain": "base", "pool_type": "uniswap",
                        "lp_usd": lp, "market_cap_usd": mcap,
                        "lp_to_mcap_ratio": lp / mcap if mcap else None,
                        "sell_tax_pct": sell, "is_honeypot": hp, "checked_at": ts})


def test_shadow_snapshot_then_followup_updates(tmp_path):
    from defi_risk import db, shadow
    conn = db.connect(tmp_path / "s.db")
    _pool(conn, "0xGOOD", lp=50_000)
    _pool(conn, "0xTHIN", lp=2_000)  # not qualifying: never tracked

    market_t0 = {"0xGOOD": {"price_usd": 0.10, "lp_usd": 50_000, "market_cap_usd": 1_000_000}}
    sec_t0 = {"0xGOOD": {"is_honeypot": 0, "sell_tax_pct": 2.0, "buy_tax_pct": 1.0,
                         "is_mintable": 0, "is_proxy": 0}}
    new = shadow.snapshot(conn, market=lambda t, c: market_t0.get(t), security=lambda t, c: sec_t0.get(t),
                          now=10)
    assert [n["token_address"] for n in new] == ["0xGOOD"]
    assert shadow.snapshot(conn, market=lambda t, c: None, security=lambda t, c: None, now=11) == []

    market_t1 = {"0xGOOD": {"price_usd": 0.15, "lp_usd": 40_000}}
    sec_t1 = {"0xGOOD": {"is_honeypot": 1, "sell_tax_pct": 12.0}}
    fu = shadow.followup(conn, market=lambda t, c: market_t1.get(t), security=lambda t, c: sec_t1.get(t),
                         now=20)
    assert len(fu) == 1
    f = fu[0]
    assert f["price_change_pct"] == pytest.approx(50.0)
    assert f["lp_retention_pct"] == pytest.approx(80.0)
    assert f["tax_changed"] == 1 and f["honeypot_changed"] == 1

    rows = shadow.summary(conn)
    assert len(rows) == 1 and rows[0]["token_address"] == "0xGOOD"
    assert rows[0]["followups"] == 1 and rows[0]["entry_price_usd"] == pytest.approx(0.10)
    assert rows[0]["price_change_pct"] == pytest.approx(50.0)


def test_shadow_small_tax_wobble_is_not_a_tax_change(tmp_path):
    from defi_risk import db, shadow
    conn = db.connect(tmp_path / "s2.db")
    _pool(conn, "0xA", lp=30_000, mcap=300_000)  # ratio 0.1 qualifies
    shadow.snapshot(conn, market=lambda t, c: {"price_usd": 1.0},
                    security=lambda t, c: {"sell_tax_pct": 3.0, "is_honeypot": 0}, now=1)
    f = shadow.followup(conn, market=lambda t, c: {"price_usd": 0.5},
                        security=lambda t, c: {"sell_tax_pct": 3.5, "is_honeypot": 0}, now=2)[0]
    assert f["tax_changed"] == 0 and f["honeypot_changed"] == 0
    assert f["price_change_pct"] == pytest.approx(-50.0)


def test_shadow_missing_market_data_is_recorded_as_unknown(tmp_path):
    from defi_risk import db, shadow
    conn = db.connect(tmp_path / "s3.db")
    _pool(conn, "0xB", lp=30_000, mcap=300_000)
    shadow.snapshot(conn, market=lambda t, c: {"price_usd": 2.0}, security=lambda t, c: None, now=1)
    f = shadow.followup(conn, market=lambda t, c: None, security=lambda t, c: None, now=2)[0]
    assert f["price_change_pct"] is None and f["lp_retention_pct"] is None
    assert f["tax_changed"] is None and f["honeypot_changed"] is None


# --- CLI wiring ---------------------------------------------------------------------------
def test_cli_parser_builds_and_every_subcommand_has_a_handler():
    from defi_risk import cli
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.dest == "cmd")
    expected = {"audit-contract", "analyze-flows", "sim-curve", "discover", "check-pool",
                "build-report", "validate-benchmark", "shadow-track"}
    assert expected <= set(sub.choices)
    for name in expected:
        ns = parser.parse_args([name] + {
            "audit-contract": ["--address", "0x" + "1" * 40, "--chain", "eth"],
            "analyze-flows": ["--address", "0x1", "--csv", "x.csv"],
            "sim-curve": ["--virtual-quote", "1", "--virtual-token", "1", "--position-usd", "1"],
            "check-pool": ["--token", "T", "--chain", "base"],
        }.get(name, []))
        assert callable(ns.func), name


# --- contract rule tuning ---------------------------------------------------------------
PAUSE_TRANSFER_TRAP = """
contract LockToken { bool paused; address owner;
  function pause() external onlyOwner { paused = true; }
  function _transfer(address a, address b, uint256 v) internal { require(!paused); }
  modifier onlyOwner() { require(msg.sender == owner); _; } }"""


def test_pause_only_trap_crosses_alert_threshold():
    from defi_risk import validator as v
    rep = ca.analyse_source(PAUSE_TRANSFER_TRAP)
    assert "pause_switch" in rep["admin_privileges"]
    assert rep["risk_score"] >= v.CONTRACT_THRESHOLD
    assert ca.WEIGHTS["pause_switch"] >= 15


def test_bounded_fee_setter_is_not_flagged():
    src = """contract C { uint256 public constant MAX_FEE = 500; uint256 fee; address owner;
      function setFee(uint256 f) external onlyOwner { require(f <= MAX_FEE); fee = f; }
      function setTax(uint256 t) external onlyOwner { require(t <= 1000); tax = t; } }"""
    bounded, unbounded = ca.bounded_fee_setters(src)
    assert set(bounded) == {"setFee", "setTax"} and unbounded == []
    rep = ca.analyse_source(src)
    assert "mutable_fees" not in rep["admin_privileges"]
    assert rep["admin_privileges"]["bounded_fee_setters"] == ["setFee", "setTax"]
    assert rep["risk_score"] < 15


def test_unbounded_fee_setter_is_still_flagged_alongside_bounded_one():
    src = """contract C { function setFee(uint256 f) external onlyOwner { require(f <= MAX_FEE); }
      function setBuyTax(uint256 t) external onlyOwner { buyTax = t; } }"""
    rep = ca.analyse_source(src)
    assert rep["admin_privileges"]["mutable_fees"] == ["setBuyTax"]
    assert rep["admin_privileges"]["bounded_fee_setters"] == ["setFee"]


def test_revert_style_cap_counts_as_bound():
    src = """contract C { function setFee(uint256 f) external onlyOwner {
      if (f > 300) revert TooHigh(); fee = f; } }"""
    assert ca.bounded_fee_setters(src)[0] == ["setFee"]


# --- shadow summary metrics ------------------------------------------------------------
def test_shadow_summary_metrics_math(tmp_path):
    from defi_risk import db, shadow, validator
    conn = db.connect(tmp_path / "sum.db")
    # four tracked pools with one followup each
    specs = [  # token, entry price, latest price, lp retention, honeypot flip, tax flip
        ("0xA", 1.0, 2.0, 120.0, 0, 0),    # +100%, active, no flip
        ("0xB", 1.0, 0.5, 60.0, 0, 1),     # -50%, active, tax flip
        ("0xC", 1.0, 0.1, 5.0, 1, 0),      # -90%, rugged (LP < 20 and honeypot flip)
        ("0xD", 2.0, 2.2, 100.0, 0, 0),    # +10%, active, no flip
    ]
    for i, (tok, p0, p1, lp, hp, tax) in enumerate(specs):
        conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, observed_at,"
                     " price_usd, lp_usd, is_honeypot, sell_tax_pct) VALUES (?,?,?,?,?,?,?,?)",
                     (tok, "base", "entry", 1, p0, 100_000.0, 0, 2.0))
        eid = conn.execute("SELECT id FROM shadow_observations WHERE token_address=? AND kind='entry'",
                           (tok,)).fetchone()[0]
        conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, ref_id, observed_at,"
                     " price_usd, lp_usd, price_change_pct, lp_retention_pct, tax_changed,"
                     " honeypot_changed) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                     (tok, "base", "followup", eid, 2, p1, 100_000.0 * lp / 100,
                      (p1 / p0 - 1) * 100, lp, tax, hp))
    conn.commit()
    m = shadow.summary_metrics(conn)
    assert m["tracked_pools"] == 4
    assert m["followed_pools"] == 4
    assert m["active_pct"] == pytest.approx(75.0)          # B, A, D have LP >= 50%
    assert m["rugged_pct"] == pytest.approx(25.0)          # C only
    assert m["median_return_pct"] == pytest.approx(-20.0)  # median of [100, -50, -90, 10]
    assert m["mean_return_pct"] == pytest.approx((100 - 50 - 90 + 10) / 4)
    assert m["flip_pools"] == 2                            # B (tax) and C (honeypot)
    text = validator.format_shadow_summary(m)
    assert "tracked pools" in text and "active" in text


def test_shadow_summary_empty_and_pending(tmp_path):
    from defi_risk import db, shadow
    conn = db.connect(tmp_path / "empty2.db")
    m = shadow.summary_metrics(conn)
    assert m["tracked_pools"] == 0 and m["active_pct"] is None and m["median_return_pct"] is None
    conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, observed_at)"
                 " VALUES ('0xP','base','entry',1)")
    conn.commit()
    m = shadow.summary_metrics(conn)
    assert m["tracked_pools"] == 1 and m["followed_pools"] == 0 and m["active_pct"] is None


# --- email notifier (SMTP mocked) ---------------------------------------------------------
SENTINEL_USER = "sentinel-sender.8c1f@example.invalid"
SENTINEL_TO = "sentinel-recipient.9d2e@example.invalid"
SENTINEL_PASS = "sentinel-app-pw-7f3a"


def _smtp_env(monkeypatch):
    monkeypatch.setenv("SMTP_USER", SENTINEL_USER)
    monkeypatch.setenv("SMTP_APP_PASSWORD", SENTINEL_PASS)
    monkeypatch.setenv("ALERT_EMAIL_TO", SENTINEL_TO)


class _FakeSMTP:
    instances = []
    fail_with = None

    def __init__(self, host, port, context=None, timeout=None):
        self.host, self.port = host, port
        self.logins, self.sent = [], []
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def login(self, user, pwd):
        if _FakeSMTP.fail_with:
            raise _FakeSMTP.fail_with
        self.logins.append((user, pwd))

    def send_message(self, msg):
        self.sent.append(msg)


@pytest.fixture
def fake_smtp(monkeypatch):
    from defi_risk import emailer
    _FakeSMTP.instances = []
    _FakeSMTP.fail_with = None
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _FakeSMTP)
    return emailer


def test_email_sent_over_ssl_and_status_is_generic(monkeypatch, fake_smtp, capsys):
    _smtp_env(monkeypatch)
    status = fake_smtp.send_summary_if_due("DeFi scan", ["Qualified: 2"], due=True)
    out, err = capsys.readouterr()
    assert status == "Email alert sent"
    srv = _FakeSMTP.instances[0]
    assert (srv.host, srv.port) == ("smtp.gmail.com", 465)
    assert srv.logins == [(SENTINEL_USER, SENTINEL_PASS)]
    msg = srv.sent[0]
    assert msg["To"] == SENTINEL_TO and msg["From"] == SENTINEL_USER
    # no address or password in anything printed
    for secret in (SENTINEL_USER, SENTINEL_TO, SENTINEL_PASS):
        assert secret not in out and secret not in err
    assert out.strip() == "Email alert sent"


def test_email_failure_logs_only_exception_class(monkeypatch, fake_smtp, capsys):
    import smtplib
    _smtp_env(monkeypatch)
    _FakeSMTP.fail_with = smtplib.SMTPAuthenticationError(
        535, f"Bad credentials for {SENTINEL_USER} {SENTINEL_PASS}".encode())
    status = fake_smtp.send_summary_if_due("DeFi scan", ["x"], due=True)
    out, err = capsys.readouterr()
    assert status == "Email failed (SMTPAuthenticationError)"
    assert SENTINEL_USER not in out + err and SENTINEL_PASS not in out + err


def test_email_skipped_when_unconfigured(monkeypatch, fake_smtp, capsys):
    for k in ("SMTP_USER", "SMTP_APP_PASSWORD", "ALERT_EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)
    status = fake_smtp.send_summary_if_due("DeFi scan", ["x"], due=True)
    out, _ = capsys.readouterr()
    assert status == "Email skipped (SMTP not configured)"
    assert _FakeSMTP.instances == []  # no connection attempted
    assert "@" not in out


def test_email_not_due_sends_nothing(monkeypatch, fake_smtp, capsys):
    _smtp_env(monkeypatch)
    status = fake_smtp.send_summary_if_due("DeFi scan", ["x"], due=False)
    assert status == "Email not due (no alert conditions)"
    assert _FakeSMTP.instances == []


def test_attachment_is_pdf_and_named(monkeypatch, tmp_path):
    from defi_risk import emailer
    _smtp_env(monkeypatch)
    pdf = tmp_path / "defi_risk_report.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    msg = emailer.build_message(emailer.smtp_config(), "s", ["l"], pdf)
    parts = [p for p in msg.iter_attachments()]
    assert len(parts) == 1
    assert parts[0].get_content_type() == "application/pdf"
    assert parts[0].get_filename() == "defi_risk_report.pdf"


def test_smtp_config_requires_all_three(monkeypatch):
    from defi_risk import emailer
    _smtp_env(monkeypatch)
    monkeypatch.setenv("ALERT_EMAIL_TO", "   ")
    assert emailer.smtp_config() is None


# --- PDF output ----------------------------------------------------------------------------
def _pdf_pages(data: bytes) -> int:
    import re
    return len(re.findall(rb"/Type\s*/Page(?!s)\b", data))


def test_pdf_has_header_and_nonempty_pages(tmp_path):
    from defi_risk import db, report_pdf
    conn = _seeded_db(tmp_path)
    _pool(conn, "0xPDFTOKEN", lp=40_000, mcap=400_000)
    data = report_pdf.build_pdf_bytes(conn, generated_at=0)
    assert data.startswith(b"%PDF-")
    assert data.rstrip().endswith(b"%%EOF")
    assert _pdf_pages(data) >= 1
    out = report_pdf.build_pdf(conn, tmp_path / "nested" / "r.pdf")
    assert out.read_bytes()[:5] == b"%PDF-" and out.stat().st_size > 1000


def test_pdf_renders_empty_database(tmp_path):
    from defi_risk import db, report_pdf
    conn = db.connect(tmp_path / "empty3.db")
    data = report_pdf.build_pdf_bytes(conn)
    assert data.startswith(b"%PDF-") and _pdf_pages(data) >= 1


def test_pdf_text_is_ascii_safe():
    from defi_risk import report_pdf
    assert report_pdf.ascii_text("café ☃") == "caf? ?"
    assert report_pdf.ascii_text("x" * 200, 20).endswith("...")
    assert len(report_pdf.ascii_text("x" * 200, 20)) == 20


def test_shadow_alerts_flag_rugs_and_flips(tmp_path):
    from defi_risk import db, report_pdf
    conn = db.connect(tmp_path / "al.db")
    for tok, lp, hp, tax in [("0xR", 5.0, 0, 0), ("0xT", 90.0, 0, 1), ("0xOK", 95.0, 0, 0)]:
        conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, observed_at,"
                     " price_usd, lp_usd) VALUES (?,?,?,?,?,?)", (tok, "base", "entry", 1, 1.0, 1000.0))
        eid = conn.execute("SELECT id FROM shadow_observations WHERE token_address=?",
                           (tok,)).fetchone()[0]
        conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, ref_id, observed_at,"
                     " price_usd, lp_retention_pct, tax_changed, honeypot_changed, price_change_pct)"
                     " VALUES (?,?,?,?,?,?,?,?,?,?)", (tok, "base", "followup", eid, 2, 1.0, lp,
                                                       tax, hp, 0.0))
    conn.commit()
    alerts = {a["token_address"]: a for a in report_pdf.shadow_alerts(conn)}
    assert set(alerts) == {"0xR", "0xT"}
    assert alerts["0xR"]["rugged"] is True and alerts["0xT"]["flipped"] is True


def _pdf_pages(data: bytes) -> int:
    import re
    return len(re.findall(rb"/Type\s*/Page(?!s)\b", data))


# --- reset-demo -------------------------------------------------------------------------
def test_reset_demo_removes_only_synthetic_rows(tmp_path):
    from defi_risk import db
    conn = db.connect(tmp_path / "demo.db")
    # synthetic: sample audit from a local file, demo flows, sim-curve without a token
    db.save_audit(conn, {"address": "/tmp/sample_yield.sol", "chain": "local", "name": "sample",
                         "is_verified": False, "risk_score": 60, "admin_privileges": {},
                         "audited_at": 1})
    db.save_flows(conn, "0xDEMOPROTOCOL", [{"date": "2026-01-01", "daily_inflow": 1,
                                            "daily_outflow": 1, "net_flow": 0,
                                            "cumulative_net": 0, "outflow_inflow_ratio": 1}])
    db.save_curve(conn, {"token_address": None, "target_multiplier": 2.0,
                         "required_inflow_usd": 1.0, "timestamp": 1})
    # live: audit by address, a pool, a shadow observation, a live curve with a token
    db.save_audit(conn, {"address": "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2", "chain": "eth",
                         "name": "WETH9", "is_verified": True, "risk_score": 0,
                         "admin_privileges": {}, "audited_at": 2})
    db.save_pool(conn, {"token_address": "0xT", "chain": "base", "lp_usd": 40_000,
                        "lp_to_mcap_ratio": 0.2, "checked_at": 3})
    conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, observed_at)"
                 " VALUES ('0xT','base','entry',1)")
    db.save_curve(conn, {"token_address": "0xT", "target_multiplier": 2.0,
                         "required_inflow_usd": 5.0, "timestamp": 2})
    conn.commit()

    dry = db.reset_demo(conn, dry_run=True)
    assert dry == {"contract_audits": 1, "tvl_flows": 1, "curve_models": 1}
    assert conn.execute("SELECT COUNT(*) FROM tvl_flows").fetchone()[0] == 1  # dry run deletes nothing

    counts = db.reset_demo(conn)
    assert counts == {"contract_audits": 1, "tvl_flows": 1, "curve_models": 1}
    assert conn.execute("SELECT COUNT(*) FROM contract_audits WHERE address LIKE '0xC02%'").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM contract_audits WHERE chain='local'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM tvl_flows").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM pool_metrics").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM shadow_observations").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM curve_models WHERE token_address='0xT'").fetchone()[0] == 1
    assert db.reset_demo(conn) == {"contract_audits": 0, "tvl_flows": 0, "curve_models": 0}  # idempotent


def test_reset_demo_cli_command_runs(tmp_path, monkeypatch, capsys):
    from defi_risk import cli, db
    real_connect = db.connect
    monkeypatch.setattr(cli.db, "connect", lambda *a, **k: real_connect(tmp_path / "cli.db"))
    assert cli.main(["reset-demo", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would remove" in out and "kept:" in out


# --- opportunity radar -----------------------------------------------------------------
from opportunity_radar import collectors as oc  # noqa: E402
from opportunity_radar import db as odb  # noqa: E402
from opportunity_radar import scorer as osc  # noqa: E402
from opportunity_radar import cli as ocli  # noqa: E402

NOW = 1_800_000_000


def test_parse_polymarket_and_hn_shapes():
    poly = oc.parse_polymarket([{"id": 7, "question": "Will X?", "slug": "x", "liquidityNum": 900,
                                 "bestBid": 0.48, "bestAsk": 0.49, "createdAt": "2026-11-29T10:00:00Z"}])
    assert poly[0]["source"] == "polymarket" and poly[0]["liquidity_usd"] == 900
    assert poly[0]["spread"] == pytest.approx(0.01)
    assert poly[0]["published_at"] == int(__import__("datetime").datetime(
        2026, 11, 29, 10, tzinfo=__import__("datetime").timezone.utc).timestamp())
    hn = oc.parse_hn({"hits": [{"objectID": "9", "title": "Show HN: tool", "points": 12,
                                "created_at_i": NOW}, {"title": "no id"}]})
    assert len(hn) == 1 and hn[0]["published_at"] == NOW and hn[0]["points"] == 12


def test_parse_protocols_and_raises_skip_incomplete_rows():
    prot = oc.parse_protocols([{"slug": "p", "name": "P", "listedAt": NOW, "tvl": None},
                               {"name": "no slug"}])
    assert [p["external_id"] for p in prot] == ["p"]
    raises = oc.parse_raises({"raises": [{"name": "A", "amount": 5, "date": NOW,
                                          "round": "Seed", "leadInvestors": ["Fund"]},
                                         {"amount": 1}]})
    assert len(raises) == 1 and raises[0]["has_lead"] is True and raises[0]["amount_musd"] == 5


class _JsonResp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._p = payload

    def json(self):
        if self._p is None:
            raise ValueError("no json")
        return self._p


def test_get_json_maps_402_429_and_timeouts(monkeypatch):
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: _JsonResp(402))
    with pytest.raises(oc.CollectorError, match="402"):
        oc._get_json("https://x")
    monkeypatch.setattr(oc.requests, "get", lambda *a, **k: _JsonResp(429))
    with pytest.raises(oc.CollectorError, match="429"):
        oc._get_json("https://x")

    def boom(*a, **k):
        raise oc.requests.Timeout()
    monkeypatch.setattr(oc.requests, "get", boom)
    with pytest.raises(oc.CollectorError, match="timeout"):
        oc._get_json("https://x")


def test_collect_all_survives_a_failing_source():
    def ok():
        return [{"source": "hn_show", "external_id": "1", "title": "t"}]

    def paid():
        raise oc.CollectorError("HTTP 402")

    def crash():
        raise KeyError("shape changed")
    items, status = oc.collect_all({"hn": ok, "raises": paid, "other": crash})
    assert len(items) == 1
    assert status["hn"].startswith("ok") and status["raises"] == "skipped: HTTP 402"
    assert status["other"] == "skipped: KeyError"


def test_dedupe_by_source_and_external_id(tmp_path):
    conn = odb.connect(tmp_path / "opp.db")
    item = {"source": "hn_show", "external_id": "42", "title": "Tool", "url": "u"}
    assert odb.upsert(conn, item, 50.0, ["a"], now=NOW) is True
    assert odb.upsert(conn, {**item, "title": "Tool v2"}, 55.0, ["b"], now=NOW + 60) is False
    rows = conn.execute("SELECT * FROM opportunities").fetchall()
    assert len(rows) == 1 and rows[0]["title"] == "Tool v2" and rows[0]["score"] == 55.0
    assert rows[0]["first_seen"] == NOW and rows[0]["last_seen"] == NOW + 60
    # same id from a different source is a different item
    assert odb.upsert(conn, {**item, "source": "polymarket"}, 10.0, [], now=NOW) is True
    assert conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 2


def test_scorer_freshness_and_spam_and_bounds():
    fresh = {"source": "hn_show", "title": "Show HN: free open source tool", "published_at": NOW - 3600,
             "points": 20, "url": "u"}
    old = {**fresh, "published_at": NOW - 30 * 86400}
    s_fresh, _, _ = osc.score_item(fresh, NOW)
    s_old, _, _ = osc.score_item(old, NOW)
    assert s_fresh - s_old == pytest.approx(25)
    assert s_fresh <= 100 and s_old >= 0

    spam = {"source": "hn_show", "title": "Guaranteed ROI: deposit to unlock your bonus",
            "published_at": NOW, "points": 999, "url": "u"}
    score, reasons, flags = osc.score_item(spam, NOW)
    assert score == 0 and flags == ["spam"]
    assert osc.score_item({"source": "hn_show", "title": "Send ETH to receive a 100% return"}, NOW)[0] == 0


def test_scorer_rewards_thin_polymarket_book_and_never_exceeds_100():
    thin = {"source": "polymarket", "title": "Will the thing happen?", "liquidity_usd": 2_000,
            "spread": 0.01, "published_at": NOW - 600}
    s, reasons, _ = osc.score_item(thin, NOW)
    assert s >= 25 and any("thin book" in r for r in reasons)
    everything = {"source": "hn_show", "title": "defi free open source airdrop tool", "points": 500,
                  "url": "u", "published_at": NOW}
    # maximum reachable for a Show HN item under the current rules is 70; the 100 cap is a guard
    assert osc.score_item(everything, NOW)[0] == 70


def test_run_scan_flags_only_new_items_above_threshold(tmp_path):
    conn = odb.connect(tmp_path / "scan.db")

    def fetchers_for(items):
        return {"hn": lambda: items}
    hot = [{"source": "hn_show", "external_id": "1", "title": "Show HN: free open source DeFi tool",
            "url": "u", "published_at": NOW, "points": 30}]
    first = ocli.run_scan(60, fetchers=fetchers_for(hot), now=NOW, conn=conn)
    assert len(first["net_new_qualifying"]) == 1
    second = ocli.run_scan(60, fetchers=fetchers_for(hot), now=NOW + 60, conn=conn)
    assert second["net_new_qualifying"] == []  # seen before, not net-new
    assert conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0] == 1


def test_radar_items_missing_database_is_none_and_not_created(tmp_path):
    from defi_risk import report_pdf
    missing = tmp_path / "nope.db"
    assert report_pdf.radar_items(missing, NOW) is None
    assert not missing.exists()


def test_combined_pdf_includes_radar_section(tmp_path):
    from defi_risk import db, report_pdf
    defi = db.connect(tmp_path / "defi.db")
    radar_path = tmp_path / "radar.db"
    rc = odb.connect(radar_path)
    odb.upsert(rc, {"source": "hn_show", "external_id": "7", "title": "Show HN: free tool",
                    "url": "https://example.com", "published_at": NOW}, 70.0, ["fresh"], now=NOW)
    rc.close()
    items = report_pdf.radar_items(radar_path, NOW)
    from opportunity_radar import scorer as _sc
    expected = _sc.score_item({"source": "hn_show", "title": "Show HN: free tool", "url": "https://example.com",
                               "published_at": NOW}, NOW)[0]
    assert items and items[0]["score"] == expected  # rescored with the current rules
    with_radar = report_pdf.build_pdf_bytes(defi, generated_at=NOW, radar_db=radar_path)
    without = report_pdf.build_pdf_bytes(defi, generated_at=NOW, radar_db=tmp_path / "none.db")
    assert with_radar.startswith(b"%PDF-") and without.startswith(b"%PDF-")
    assert _pdf_pages(with_radar) >= 1
    assert len(with_radar) > len(without)  # the radar rows add content


def test_goplus_body_rate_limit_code_4029_is_rate_limited(monkeypatch):
    _no_sleep(monkeypatch)
    monkeypatch.setattr(ls.requests, "get", lambda url, headers=None, timeout=None:
                        _FakeResp({"code": 4029, "message": "too many requests"}))
    with pytest.raises(ls.RateLimited):
        ls.goplus_security("0xT", "base")


def test_shadow_default_security_returns_none_when_goplus_fails(monkeypatch):
    from defi_risk import shadow
    def fail(*a, **k):
        raise RuntimeError("goplus error 4029: too many requests")
    monkeypatch.setattr(shadow.ls, "goplus_security", fail)
    assert shadow.default_security("0xT", "base") is None


def test_ascii_text_maps_typographic_punctuation():
    from defi_risk import report_pdf
    assert report_pdf.ascii_text("a—b–c") == "a-b-c"
    assert report_pdf.ascii_text("“q” ‘x’") == "\"q\" 'x'"
    assert report_pdf.ascii_text("wait…") == "wait..."
    assert "?" not in report_pdf.ascii_text("—–“”‘’…")


# --- EVM audits during discovery and the watchlist -----------------------------------------
def _rep(addr, chain, verified=True, score=10):
    return {"address": addr, "chain": chain, "name": f"C{addr[-4:]}", "is_verified": verified,
            "yield_mechanism": "none_detected", "risk_score": score,
            "admin_privileges": {}, "audited_at": 1}


def _evm(n, chain="base", prefix="0x"):
    return [(chain, f"0x{i:040x}") for i in range(1, n + 1)]


def test_audit_candidates_capped_at_five_verified(monkeypatch):
    cands = _evm(7)  # 7 candidates, all verified
    calls = []

    def audit(addr, chain):
        calls.append(addr)
        return _rep(addr, chain)
    out = ls.audit_evm_candidates(cands, audit, sleeper=lambda s: None)
    assert len(out["audited"]) == 5 and len(calls) == 5


def test_audit_skips_unverified_without_counting_and_ignores_non_evm():
    cands = [("base", "0x" + "1" * 40), ("sol", "SoLMint"), ("eth", "0x" + "2" * 40)] + _evm(6, "bsc")
    verified = {"0x" + "1" * 40: False}

    def audit(addr, chain):
        return _rep(addr, chain, verified=verified.get(addr, True))
    out = ls.audit_evm_candidates(cands, audit, sleeper=lambda s: None)
    addrs = [r["address"] for r in out["audited"]]
    assert "0x" + "1" * 40 not in addrs            # unverified
    assert "SoLMint" not in addrs                  # not EVM
    assert len(addrs) == 5 and out["skipped"]["unverified"] == 1


def test_audit_candidates_dedupe_and_survive_errors():
    cands = [("base", "0xABC" + "0" * 37), ("base", "0xabc" + "0" * 37)]  # same address, different case

    def audit(addr, chain):
        raise RuntimeError("explorer down")
    out = ls.audit_evm_candidates(cands, audit, sleeper=lambda s: None)
    assert out["audited"] == [] and out["skipped"] == {"RuntimeError": 1}


def test_run_evm_audits_persists_discovery_and_watchlist(tmp_path, monkeypatch):
    from defi_risk import db
    conn = db.connect(tmp_path / "aud.db")
    watch = tmp_path / "audit_watchlist.json"
    custom = "0x" + "9" * 40
    watch.write_text(json.dumps([{"address": custom, "chain": "bsc"}]), encoding="utf-8")
    monkeypatch.setenv("ETHERSCAN_API_KEY", "test-key")
    res = {"qualified": [{"token_address": "0x" + "a" * 40, "chain": "base"}],
           "rejected": [{"token_address": "0x" + "b" * 40, "chain": "base", "code": "low_lp_usd"}]}
    seen_flows = []
    summary = ls.run_evm_audits(conn, res,
                                audit_fn=lambda a, c: _rep(a, c, score=60),
                                flow_fn=lambda c, a: (seen_flows.append((c, a)) or {"status": "ok"}),
                                watchlist_path=watch, sleeper=lambda s: None)
    rows = conn.execute("SELECT address, chain, risk_score FROM contract_audits ORDER BY address").fetchall()
    assert {r["address"] for r in rows} == {"0x" + "a" * 40, "0x" + "b" * 40, custom}
    assert summary["discovery"]["audited"] == 2 and summary["watchlist"]["audited"] == 1
    assert seen_flows == [("bsc", custom)]


def test_watchlist_missing_file_is_a_clean_noop(tmp_path):
    entries, note = ls.load_watchlist(tmp_path / "missing.json")
    assert entries == [] and note is None


def test_watchlist_drops_invalid_entries_and_reports_count(tmp_path):
    p = tmp_path / "w.json"
    p.write_text(json.dumps([{"address": "0x" + "1" * 40, "chain": "base"},
                             {"address": "not-an-address", "chain": "base"},
                             {"address": "0x" + "2" * 40, "chain": "sol"},
                             "junk"]), encoding="utf-8")
    entries, note = ls.load_watchlist(p)
    assert entries == [("base", "0x" + "1" * 40)]
    assert "3 invalid" in note
    p.write_text("{not json", encoding="utf-8")
    assert ls.load_watchlist(p) == ([], "watchlist unreadable (not valid JSON)")


def test_run_evm_audits_without_key_skips_with_note(tmp_path, monkeypatch):
    from defi_risk import db
    conn = db.connect(tmp_path / "nokey.db")
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)
    res = {"qualified": [{"token_address": "0x" + "c" * 40, "chain": "base"}], "rejected": []}
    summary = ls.run_evm_audits(conn, res, watchlist_path=tmp_path / "none.json")
    assert summary["notes"] == ["ETHERSCAN_API_KEY not set; EVM audits skipped"]
    assert conn.execute("SELECT COUNT(*) FROM contract_audits").fetchone()[0] == 0


def test_watch_flow_skips_without_price_and_saves_flows_with_price(tmp_path):
    from defi_risk import db
    from defi_risk import contract_auditor as ca2
    conn = db.connect(tmp_path / "flow.db")
    contract = "0x" + "d" * 40
    assert ls.watch_flow(conn, "bsc", contract, price_fn=lambda a, c: None)["status"].startswith("skipped")

    day = 1_767_225_600
    user = "0x" + "ee" * 20
    logs = [{"topics": [ca2.DEPOSIT_TOPIC, _topic(user)], "data": _word(2 * 10**18),
             "timeStamp": hex(day)},
            {"topics": [ca2.WITHDRAWAL_TOPIC, _topic(user)], "data": _word(10**18),
             "timeStamp": hex(day + 86400)}]
    out = ls.watch_flow(conn, "bsc", contract, price_fn=lambda a, c: 1000.0,
                        fetch_logs=lambda a, c, days, topics: (logs, "rpc"))
    assert out["status"].startswith("ok")
    rows = conn.execute("SELECT date, daily_inflow, daily_outflow FROM tvl_flows WHERE protocol_address=?",
                        (contract,)).fetchall()
    assert len(rows) == 2 and rows[0]["daily_inflow"] == 2000.0 and rows[1]["daily_outflow"] == 1000.0


def test_section4_lists_persisted_audits(tmp_path):
    from defi_risk import db, report_pdf
    conn = db.connect(tmp_path / "pdf4.db")
    empty = report_pdf.build_pdf_bytes(conn, generated_at=0, radar_db=tmp_path / "none.db")
    db.save_audit(conn, _rep("0x" + "e" * 40, "base", score=72))
    db.save_audit(conn, _rep("0x" + "f" * 40, "bsc", score=5))
    assert report_pdf.snapshot_stats(conn)["audits"] == 2
    full = report_pdf.build_pdf_bytes(conn, generated_at=0, radar_db=tmp_path / "none.db")
    assert full.startswith(b"%PDF-") and len(full) > len(empty)


# --- EVM audit queue, warnings and the Section 2 high-risk note ----------------------------
def test_high_risk_warning_for_qualifying_evm_token_only():
    from defi_risk import report_pdf as rp
    tok = "0x" + "7" * 40
    pools = [{"token_address": tok, "chain": "base"},
             {"token_address": "0x" + "8" * 40, "chain": "bsc"},           # no audit saved
             {"token_address": "7k35SolMint", "chain": "sol"}]             # Solana: never audited here
    audits = [{"address": tok, "chain": "base", "name": "BackdoorTax", "risk_score": 72.0,
               "admin_privileges_json": json.dumps({"upgradeable_proxy": ["delegatecall"],
                                                    "admin_vault_sweep": ["emergencyWithdraw"]})},
              {"address": "7k35SolMint", "chain": "sol", "name": "x", "risk_score": 90,
               "admin_privileges_json": "{}"}]
    out = rp.high_risk_warnings(pools, audits)
    assert len(out) == 1 and out[0]["token"] == tok and out[0]["score"] == 72.0
    text = rp.warning_text(out[0])
    assert text.startswith("WARNING: BackdoorTax (base 0x") and "72" in text
    assert "admin_vault_sweep, upgradeable_proxy" in text and "GoPlus" in text


def test_high_risk_threshold_is_strictly_above_fifty():
    from defi_risk import report_pdf as rp
    tok = "0x" + "6" * 40
    pools = [{"token_address": tok, "chain": "eth"}]
    at_50 = [{"address": tok, "chain": "eth", "name": "A", "risk_score": 50, "admin_privileges_json": "{}"}]
    over = [{"address": tok, "chain": "eth", "name": "A", "risk_score": 51, "admin_privileges_json": "{}"}]
    assert rp.high_risk_warnings(pools, at_50) == []
    assert len(rp.high_risk_warnings(pools, over)) == 1


def test_high_risk_pdf_builds_with_warning_present(tmp_path):
    from defi_risk import db, report_pdf
    conn = db.connect(tmp_path / "hr.db")
    tok = "0x" + "5" * 40
    _pool(conn, tok, lp=40_000, mcap=400_000)
    conn.execute("UPDATE pool_metrics SET chain='base' WHERE token_address=?", (tok,))
    conn.commit()
    db.save_audit(conn, {"address": tok, "chain": "base", "name": "RugBase", "is_verified": True,
                         "yield_mechanism": "unbacked_internal_balance_payout", "risk_score": 70,
                         "admin_privileges": {"admin_vault_sweep": ["emergencyWithdraw"]}, "audited_at": 1})
    data = report_pdf.build_pdf_bytes(conn, generated_at=0, radar_db=tmp_path / "none.db")
    assert data.startswith(b"%PDF-") and _pdf_pages(data) >= 1


def test_audit_queue_always_includes_unaudited_qualifying_pools(tmp_path):
    from defi_risk import db
    conn = db.connect(tmp_path / "queue.db")
    q = "0x" + "1" * 40
    already = "0x" + "2" * 40
    db.save_audit(conn, _rep(already, "base"))              # qualifying but already audited
    others = [("base", "0x" + f"{i:040x}") for i in range(10, 18)]  # 8 non-qualifying candidates
    res = {"qualified": [{"token_address": q, "chain": "base"},
                         {"token_address": already, "chain": "base"}],
           "rejected": [{"token_address": a, "chain": c, "code": "low_lp_usd"} for c, a in others]}
    seen = []

    def audit(addr, chain):
        seen.append(addr)
        return _rep(addr, chain)
    summary = ls.run_evm_audits(conn, res, audit_fn=audit, flow_fn=lambda c, a: {"status": "ok"},
                                watchlist_path=tmp_path / "none.json", sleeper=lambda s: None)
    assert q in seen and already not in seen          # qualifying pool queued once, saved one skipped
    assert summary["discovery"]["queued_qualifying"] == 1
    assert len([a for a in seen if a != q]) == 5      # others still capped at five


def test_failures_become_one_line_warnings_without_the_key(tmp_path, monkeypatch):
    from defi_risk import db
    conn = db.connect(tmp_path / "warn.db")
    secret = "SECRET-KEY-VALUE-123"
    monkeypatch.setenv("ETHERSCAN_API_KEY", secret)
    res = {"qualified": [{"token_address": "0x" + "a" * 40, "chain": "base"}],
           "rejected": [{"token_address": "0x" + "b" * 40, "chain": "bsc", "code": "low_lp_usd"},
                        {"token_address": "0x" + "c" * 40, "chain": "eth", "code": "low_lp_usd"}]}

    def audit(addr, chain):
        if addr == "0x" + "a" * 40:
            raise RuntimeError(f"explorer error: Invalid API Key {secret}")
        return {**_rep(addr, chain), "is_verified": addr != "0x" + "b" * 40}
    summary = ls.run_evm_audits(conn, res, audit_fn=audit, flow_fn=lambda c, a: {"status": "ok"},
                                watchlist_path=tmp_path / "none.json", sleeper=lambda s: None)
    warns = summary["warnings"]
    assert any("base 0x" + "a" * 40 in w and "RuntimeError" in w for w in warns)
    assert any("bsc 0x" + "b" * 40 in w and "not verified" in w for w in warns)
    assert all(secret not in w for w in warns) and any("***" in w for w in warns)
    assert all("\n" not in w for w in warns)


def test_safe_reason_truncates_and_redacts(monkeypatch):
    monkeypatch.setenv("ETHERSCAN_API_KEY", "abc123KEY")
    r = ls.safe_reason(ValueError("bad key abc123KEY\nnext line " + "x" * 300))
    assert "abc123KEY" not in r and "\n" not in r and len(r) <= 200
    assert r.startswith("ValueError: ")


# --- Section 2 tracking columns: Age and LP kept -------------------------------------------
def test_format_age_hours_then_days():
    from defi_risk import report_pdf as rp
    assert rp.format_age(4 * 3600) == "4h"
    assert rp.format_age(28 * 3600) == "28h"
    assert rp.format_age(47.9 * 3600) == "48h"
    assert rp.format_age(5.2 * 86400) == "5.2d"
    assert rp.format_age(-5) == "n/a" and rp.format_age(None) == "n/a"


def test_format_lp_kept_percentage():
    from defi_risk import report_pdf as rp
    assert rp.format_lp_kept(100_000, 98_000) == "98%"
    assert rp.format_lp_kept(100_000, 100_000) == "100%"
    assert rp.format_lp_kept(100_000, 150_000) == "150%"
    assert rp.format_lp_kept(0, 10) == "n/a" and rp.format_lp_kept(None, 10) == "n/a"


def test_pool_lifecycle_uses_first_snapshot_and_latest_lp(tmp_path):
    from defi_risk import db, report_pdf as rp
    conn = db.connect(tmp_path / "life.db")
    tok = "0x" + "4" * 40
    now = 1_800_000_000
    for ts, lp in [(now - 5 * 86400, 100_000), (now - 2 * 86400, 90_000), (now - 4 * 3600, 98_000)]:
        db.save_pool(conn, {"token_address": tok, "chain": "base", "lp_usd": lp,
                            "lp_to_mcap_ratio": 0.2, "checked_at": ts})
    life = rp.pool_lifecycle(conn, now)[(tok, "base")]
    assert life["age"] == "5.0d"
    assert life["lp_kept"] == "98%"


def test_section2_table_shows_age_and_lp_kept_columns(tmp_path):
    from defi_risk import db, report_pdf as rp
    conn = db.connect(tmp_path / "sec2.db")
    tok = "0x" + "3" * 40
    now = 1_800_000_000
    db.save_pool(conn, {"token_address": tok, "chain": "base", "lp_usd": 50_000,
                        "lp_to_mcap_ratio": 0.2, "checked_at": now - 28 * 3600})
    db.save_pool(conn, {"token_address": tok, "chain": "base", "lp_usd": 45_000,
                        "lp_to_mcap_ratio": 0.2, "checked_at": now - 3600})
    rows = rp.pool_lifecycle(conn, now)
    assert rows[(tok, "base")]["age"] == "28h" and rows[(tok, "base")]["lp_kept"] == "90%"
    data = rp.build_pdf_bytes(conn, generated_at=now, radar_db=tmp_path / "none.db")
    assert data.startswith(b"%PDF-") and _pdf_pages(data) >= 1


# --- PDF fixes: Section 2 LP kept from shadow, cells, n/a, Section 4 ---------------------
def test_section2_lp_kept_reflects_post_entry_shadow_drop(tmp_path):
    from defi_risk import db, report_pdf as rp
    conn = db.connect(tmp_path / "lpk.db")
    tok = "0x" + "a" * 40
    _pool(conn, tok, lp=100_000, mcap=500_000)  # first snapshot: LP 100k
    conn.execute("UPDATE pool_metrics SET chain='base' WHERE token_address=?", (tok,))
    conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, observed_at, price_usd, lp_usd)"
                 " VALUES (?,?,?,?,?,?)", (tok, "base", "entry", 1, 1.0, 100_000))
    eid = conn.execute("SELECT id FROM shadow_observations WHERE token_address=?", (tok,)).fetchone()[0]
    conn.execute("INSERT INTO shadow_observations (token_address, chain, kind, ref_id, observed_at, price_usd,"
                 " lp_usd, lp_retention_pct) VALUES (?,?,?,?,?,?,?,?)",
                 (tok, "base", "followup", eid, 2, 0.5, 10_240, 10.24))
    conn.commit()
    latest = rp.shadow_latest_lp(conn)
    assert latest[(tok, "base")] == pytest.approx(10.24)
    pool = dict(conn.execute("SELECT * FROM pool_metrics WHERE token_address=?", (tok,)).fetchone())
    row = rp.section2_rows([pool], {}, latest)[0]
    assert row[10] == "10.24% (DRAINED)"                 # not the 100% entry value
    assert "10.24%" in rp.lp_kept_cell(10.24) and rp.lp_kept_cell(None) == "n/a"


def test_section2_drained_pools_sort_last_and_active_stay_first():
    from defi_risk import report_pdf as rp
    base = {"lp_usd": 1, "market_cap_usd": 1, "lp_to_mcap_ratio": 0.1, "sell_tax_pct": 1.0,
            "is_honeypot": 0, "is_mintable": 0, "pool_type": "uniswap", "chain": "base"}
    pools = [{**base, "token_address": "0x" + "1" * 40},   # drained
             {**base, "token_address": "0x" + "2" * 40},   # active
             {**base, "token_address": "0x" + "3" * 40}]   # no shadow data
    latest = {("0x" + "1" * 40, "base"): 5.0, ("0x" + "2" * 40, "base"): 90.0}
    rows = rp.section2_rows(pools, {}, latest)
    assert rows[0][0].startswith("0x2") and rows[-1][0].startswith("0x1")
    assert rows[-1][10] == "5.00% (DRAINED)"


def test_section2_token_and_chain_are_separate_cells_with_plain_na():
    from defi_risk import report_pdf as rp
    sol = {"token_address": "GXjSWDoMQkDEbhon9ALxz8chUUsVKg3x8V3NajjDpump", "chain": "sol",
           "pool_type": None, "lp_usd": None, "market_cap_usd": None, "lp_to_mcap_ratio": None,
           "sell_tax_pct": None, "is_honeypot": None, "is_mintable": None}
    row = rp.section2_rows([sol], {}, {})[0]
    assert row[0] == "GXjSWD...pump" and row[1] == "sol"          # token and chain never merged
    assert "$" not in " ".join(row) and "\\\\" not in " ".join(row)
    assert row[2] == "n/a" and row[6] == "n/a" and row[7] == "n/a" and row[8] == "n/a"
    assert rp.abbrev_address("0x8b6d64ab9c1f0000000000000000000000007777") == "0x8b6d64...7777"


def test_fit_text_never_overflows_its_cell():
    from defi_risk import report_pdf as rp
    pdf = rp._Report(orientation="L", format="A4")
    pdf.add_page()
    pdf.set_font("Helvetica", "", 7.5)
    long = "upgradeable proxy, admin vault sweep, owner gated functions, " * 3
    fitted = pdf.fit(long, 40)
    assert fitted.endswith("...") and pdf.get_string_width(fitted) <= 40
    assert pdf.fit("short", 40) == "short"


def test_controls_text_reads_cleanly():
    from defi_risk import report_pdf as rp
    txt = rp.controls_text(json.dumps({"admin_vault_sweep": ["emergencyWithdraw"],
                                       "upgradeable_proxy": ["delegatecall"]}))
    assert txt == "admin vault sweep, upgradeable proxy"
    assert rp.controls_text("{}") == "none listed" and rp.controls_text("not json") == "none listed"


def test_radar_defillama_row_falls_back_to_defillama_page(tmp_path):
    from defi_risk import report_pdf as rp
    path = tmp_path / "radar_fb.db"
    rc = odb.connect(path)
    odb.upsert(rc, {"source": "defillama_protocols", "external_id": "some-slug",
                    "title": "New protocol listed: Some", "url": None, "published_at": NOW,
                    "listed_at": NOW},
               40.0, [], now=NOW)
    rc.close()
    items = rp.radar_items(path, NOW)
    assert items[0]["url"] == "https://defillama.com/protocol/some-slug"


# --- scoring: URLs and relevance -----------------------------------------------------------
def test_protocol_with_verified_url_outscores_one_without():
    from opportunity_radar import scorer as sc
    base = {"source": "defillama_protocols", "title": "New protocol listed: X", "summary": "",
            "published_at": NOW, "tvl_usd": 500_000}
    with_url = {**base, "url": "https://x.example", "url_verified": True}
    without = {**base, "url": "https://defillama.com/protocol/x", "url_verified": False}
    assert sc.score_item(with_url, NOW)[0] > sc.score_item(without, NOW)[0]


def test_url_less_listing_with_unknown_tvl_gets_no_early_tvl_points():
    from opportunity_radar import scorer as sc
    unknown = {"source": "defillama_protocols", "title": "New protocol listed: Y", "summary": "",
               "published_at": NOW, "tvl_usd": None, "url_verified": False}
    s, reasons, _ = sc.score_item(unknown, NOW)
    assert s == 25 and any("TVL unknown" in r for r in reasons)


def test_non_defi_show_hn_items_do_not_tie_with_defi_items():
    from opportunity_radar import scorer as sc
    tools = ["Show HN: Battery limiter for macOS", "Show HN: Chart generator for Shadcn",
             "Show HN: Note app with markdown", "Show HN: ROS2 robotics SDK"]
    defi = "Show HN: Open-source DEX aggregator and swap router"
    tool_scores = [sc.score_item({"source": "hn_show", "title": t, "summary": "", "published_at": NOW,
                                  "points": 20, "url": "u"}, NOW)[0] for t in tools]
    defi_score = sc.score_item({"source": "hn_show", "title": defi, "summary": "", "published_at": NOW,
                                "points": 20, "url": "u"}, NOW)[0]
    assert all(t < defi_score for t in tool_scores)
    assert not any(t == 50 for t in tool_scores)
    assert sc.is_relevant({"source": "hn_show", "title": defi, "summary": ""})
    assert not sc.is_relevant({"source": "hn_show", "title": tools[0], "summary": ""})


def test_protocol_without_verified_url_is_capped_below_verified_listings():
    from opportunity_radar import scorer as sc
    no_url = {"source": "defillama_protocols", "title": "New protocol listed: Z", "summary": "",
              "published_at": NOW, "tvl_usd": 100_000, "url_verified": False}
    s, reasons, _ = sc.score_item(no_url, NOW)
    assert s <= 40 and any("capped at 40" in r for r in reasons)
    verified_min = {**no_url, "tvl_usd": 5_000_000, "url_verified": True}  # freshness + URL only
    assert sc.score_item(verified_min, NOW)[0] > s


# --- DefiLlama listing age in Section 5 ---------------------------------------------------
def test_old_2025_protocol_excluded_even_when_last_seen_today_and_recent_one_kept(tmp_path):
    from defi_risk import report_pdf as rp
    path = tmp_path / "age.db"
    now = 1_800_000_000                       # "today"
    old_listed = now - 300 * 86400            # listed about 10 months ago (2025 style)
    recent_listed = now - 3 * 86400           # listed 3 days ago
    rc = odb.connect(path)
    odb.upsert(rc, {"source": "defillama_protocols", "external_id": "old-proto",
                    "title": "New protocol listed: Old", "url": "https://old.example",
                    "published_at": old_listed, "listed_at": old_listed}, 60.0, [], now=now)
    odb.upsert(rc, {"source": "defillama_protocols", "external_id": "new-proto",
                    "title": "New protocol listed: New", "url": "https://new.example",
                    "published_at": recent_listed, "listed_at": recent_listed}, 55.0, [], now=now)
    # both were refreshed by today's scan, so last_seen is today for both
    assert rc.execute("SELECT COUNT(*) FROM opportunities WHERE last_seen = ?", (now,)).fetchone()[0] == 2
    rc.close()
    titles = [i["title"] for i in rp.radar_items(path, now)]
    assert "New protocol listed: New" in titles
    assert "New protocol listed: Old" not in titles


def test_listed_at_is_stored_from_listedat_and_not_overwritten_by_later_scans(tmp_path):
    path = tmp_path / "listed.db"
    t0, t1 = 1_800_000_000 - 9 * 86400, 1_800_000_000
    rc = odb.connect(path)
    item = {"source": "defillama_protocols", "external_id": "p1", "title": "New protocol listed: P",
            "url": "https://p.example", "published_at": t0, "listed_at": t0}
    odb.upsert(rc, item, 50.0, [], now=t0 + 60)
    odb.upsert(rc, {**item, "listed_at": t0 + 999}, 50.0, [], now=t1)   # later scan, different value
    row = rc.execute("SELECT listed_at, last_seen FROM opportunities WHERE external_id='p1'").fetchone()
    assert row["listed_at"] == t0 and row["last_seen"] == t1


def test_listed_at_falls_back_to_first_seen_when_listedat_missing(tmp_path):
    path = tmp_path / "fallback.db"
    now = 1_800_000_000
    rc = odb.connect(path)
    odb.upsert(rc, {"source": "defillama_protocols", "external_id": "nolist",
                    "title": "New protocol listed: N", "url": None, "published_at": None,
                    "listed_at": None}, 30.0, [], now=now)
    assert rc.execute("SELECT listed_at FROM opportunities WHERE external_id='nolist'").fetchone()[0] == now


def test_migration_backfills_listed_at_from_published_at_for_old_rows(tmp_path):
    import sqlite3
    path = tmp_path / "old_radar.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE opportunities (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,"
              " external_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT, summary TEXT,"
              " published_at INTEGER, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,"
              " score REAL, reasons_json TEXT, UNIQUE (source, external_id))")
    c.execute("INSERT INTO opportunities (source, external_id, title, published_at, first_seen, last_seen)"
              " VALUES ('defillama_protocols','old','t',1000,1,1)")
    c.commit()
    c.close()
    rc = odb.connect(path)
    assert rc.execute("SELECT listed_at FROM opportunities WHERE external_id='old'").fetchone()[0] == 1000


def test_collector_parses_listedat_into_listed_at():
    from opportunity_radar import collectors as oc
    out = oc.parse_protocols([{"slug": "s", "name": "S", "listedAt": 1_799_000_000, "tvl": 5}])
    assert out[0]["listed_at"] == 1_799_000_000
    out2 = oc.parse_protocols([{"slug": "t", "name": "T"}])
    assert out2[0]["listed_at"] is None


def test_radar_read_migrates_an_old_database_instead_of_reporting_not_run(tmp_path):
    import sqlite3
    from defi_risk import report_pdf as rp
    path = tmp_path / "legacy.db"
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE opportunities (id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL,"
              " external_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT, summary TEXT,"
              " published_at INTEGER, first_seen INTEGER NOT NULL, last_seen INTEGER NOT NULL,"
              " score REAL, reasons_json TEXT, UNIQUE (source, external_id))")
    now = 1_800_000_000
    c.execute("INSERT INTO opportunities (source, external_id, title, url, published_at, first_seen,"
              " last_seen, score) VALUES ('hn_show','1','Show HN: DeFi tool','u',?,?,?,60)",
              (now, now, now))
    c.commit()
    c.close()
    items = rp.radar_items(path, now)
    assert items == []  # legacy row has no item data, so it is not shown with a stale score
    c = sqlite3.connect(path)
    c.execute("UPDATE opportunities SET item_json=? WHERE external_id='1'",
              ('{"source": "hn_show", "external_id": "1", "title": "Show HN: DeFi tool", "url": "u",'
               ' "published_at": %d}' % now,))
    c.commit()
    c.close()
    items = rp.radar_items(path, now)
    assert items and items[0]["title"] == "Show HN: DeFi tool"


# --- PDF digest email (mocked SMTP) ---------------------------------------------------------
def _digest_env(monkeypatch, digest_to=None):
    monkeypatch.setenv("SMTP_USER", "sender.digest@example.invalid")
    monkeypatch.setenv("SMTP_PASS", "digest-pass-xyz")
    monkeypatch.delenv("SMTP_APP_PASSWORD", raising=False)
    monkeypatch.delenv("ALERT_EMAIL_TO", raising=False)
    monkeypatch.delenv("SMTP_HOST", raising=False)
    monkeypatch.delenv("SMTP_PORT", raising=False)
    if digest_to is None:
        monkeypatch.delenv("DIGEST_TO", raising=False)
    else:
        monkeypatch.setenv("DIGEST_TO", digest_to)


def test_digest_defaults_and_overrides(monkeypatch):
    from defi_risk import emailer
    _digest_env(monkeypatch)
    cfg = emailer.smtp_config()
    assert cfg["host"] == "smtp.gmail.com" and cfg["port"] == 465
    assert cfg["to"] == "sender.digest@example.invalid"          # DIGEST_TO defaults to SMTP_USER
    _digest_env(monkeypatch, digest_to="reader.digest@example.invalid")
    monkeypatch.setenv("SMTP_PORT", "587")
    cfg = emailer.smtp_config()
    assert cfg["to"] == "reader.digest@example.invalid" and cfg["port"] == 587


def test_digest_subject_format():
    from defi_risk import emailer
    assert emailer.digest_subject(1_800_000_000) == "DeFi Risk Report — 2027-01-15 08:00 UTC"


def test_digest_sends_pdf_attachment_and_summary(monkeypatch, tmp_path, capsys):
    from defi_risk import emailer
    _digest_env(monkeypatch)
    pdf = tmp_path / "defi_risk_report.pdf"
    payload = b"%PDF-1.4\n% digest payload\n%%EOF\n"
    pdf.write_bytes(payload)
    _FakeSMTP.instances = []
    _FakeSMTP.fail_with = None
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _FakeSMTP)
    stats = {"pools_qualifying": 3, "high_risk_audits": 1, "alerts": [], "active_pools": 2,
             "drained_pools": 1, "shadow": {}}
    launches = [{"title": "New protocol listed: Alpha", "url": "https://alpha.example"}]
    status = emailer.send_digest(pdf, stats, launches, now=1_800_000_000)
    assert status == "Email alert sent"
    msg = _FakeSMTP.instances[0].sent[0]
    assert msg["Subject"] == "DeFi Risk Report — 2027-01-15 08:00 UTC"
    atts = list(msg.iter_attachments())
    assert len(atts) == 1
    assert atts[0].get_content_type() == "application/pdf"
    assert atts[0].get_filename() == "defi_risk_report.pdf"
    assert atts[0].get_payload(decode=True) == payload
    body = msg.get_body(preferencelist=("plain",)).get_content()
    assert "Qualifying pools: 3" in body and "1 drained" in body and "Alpha" in body
    out, err = capsys.readouterr()
    assert "sender.digest" not in out + err and "digest-pass-xyz" not in out + err


def test_digest_skipped_without_credentials(monkeypatch, tmp_path, capsys):
    from defi_risk import emailer
    for k in ("SMTP_USER", "SMTP_PASS", "SMTP_APP_PASSWORD", "ALERT_EMAIL_TO", "DIGEST_TO"):
        monkeypatch.delenv(k, raising=False)
    _FakeSMTP.instances = []
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _FakeSMTP)
    status = emailer.send_digest(tmp_path / "x.pdf", {"pools_qualifying": 0, "high_risk_audits": 0,
                                                      "alerts": [], "shadow": {}}, [])
    assert status == "Email skipped (SMTP not configured)"
    assert _FakeSMTP.instances == []


def test_cli_no_email_overrides_configured_credentials(monkeypatch, tmp_path, capsys):
    from defi_risk import cli, db, emailer
    _digest_env(monkeypatch)
    real_connect = db.connect
    monkeypatch.setattr(cli.db, "connect", lambda *a, **k: real_connect(tmp_path / "ne.db"))
    _FakeSMTP.instances = []
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _FakeSMTP)
    out = tmp_path / "r.pdf"
    assert cli.main(["build-pdf", "--out", str(out), "--no-email"]) == 0
    assert _FakeSMTP.instances == []
    assert "Email not sent (--no-email)" in capsys.readouterr().out
    assert out.read_bytes()[:5] == b"%PDF-"


def test_cli_sends_digest_when_credentials_present(monkeypatch, tmp_path, capsys):
    from defi_risk import cli, db, emailer
    _digest_env(monkeypatch)
    real_connect = db.connect
    monkeypatch.setattr(cli.db, "connect", lambda *a, **k: real_connect(tmp_path / "cs.db"))
    _FakeSMTP.instances = []
    _FakeSMTP.fail_with = None
    monkeypatch.setattr(emailer.smtplib, "SMTP_SSL", _FakeSMTP)
    assert cli.main(["build-pdf", "--out", str(tmp_path / "r2.pdf")]) == 0
    assert len(_FakeSMTP.instances) == 1
    msg = _FakeSMTP.instances[0].sent[0]
    assert msg["Subject"].startswith("DeFi Risk Report — ")
    assert [a.get_filename() for a in msg.iter_attachments()] == ["r2.pdf"]


# --- interface stripping, on-chain context, outcome labels ------------------------------------

def test_interface_declarations_are_not_admin_controls():
    from defi_risk import contract_auditor as ca
    src = """
    interface IVault { function emergencyWithdraw(uint256 pid) external; struct S { uint a; } }
    interface IFactory { function setFeeTo(address) external; }
    contract Token { function transfer(address to, uint256 v) public returns (bool) { return true; } }
    """
    rep = ca.analyse_source(src)
    assert "admin_vault_sweep" not in rep["admin_privileges"]
    assert "mutable_fees" not in rep["admin_privileges"]


def test_real_sweep_still_flagged_next_to_an_interface():
    from defi_risk import contract_auditor as ca
    src = """
    interface IERC20 { function transfer(address, uint256) external returns (bool); }
    contract Token { address owner; modifier onlyOwner() { require(msg.sender == owner); _; }
      function emergencyWithdraw() external onlyOwner { payable(owner).transfer(address(this).balance); } }
    """
    assert "admin_vault_sweep" in ca.analyse_source(src)["admin_privileges"]


def test_clone_target_parses_eip1167_bytecode():
    from defi_risk import onchain
    target = "ab" * 20
    code = "0x363d3d373d3d3d363d73" + target + "5af43d82803e903d91602b57fd5bf3"
    assert onchain.clone_target(code) == "0x" + target
    assert onchain.clone_target("0x6080604052") is None


def _fake_batch(results):
    calls = []

    def batch(url, reqs):
        calls.append(reqs)
        return results.pop(0)
    return batch, calls


def test_onchain_context_renounced_clone():
    from defi_risk import onchain
    zero_word = "0x" + "0" * 64
    code = "0x363d3d373d3d3d363d73" + "cd" * 20 + "5af43d82803e903d91602b57fd5bf3"
    batch, _ = _fake_batch([[code, zero_word, zero_word, zero_word, zero_word]])
    ctx = onchain.onchain_context("0x" + "1" * 40, "bsc", rpc_url="http://x", batch=batch)
    assert ctx["status"] == "ok" and ctx["owner_status"] == "renounced"
    assert ctx["is_minimal_clone"] is True and ctx["upgradeable"] is False


def test_onchain_context_eoa_owner_and_standard_proxy():
    from defi_risk import onchain
    owner_word = "0x" + "0" * 24 + "ee" * 20
    impl_word = "0x" + "0" * 24 + "11" * 20
    zero_word = "0x" + "0" * 64
    batch, _ = _fake_batch([["0x6080", owner_word, impl_word, zero_word, zero_word], ["0x"]])
    ctx = onchain.onchain_context("0x" + "1" * 40, "eth", rpc_url="http://x", batch=batch)
    assert ctx["owner_status"] == "eoa" and ctx["upgradeable"] is True


def test_onchain_context_failure_is_unknown_not_safe():
    from defi_risk import onchain

    def boom(url, reqs):
        raise RuntimeError("rpc down")
    ctx = onchain.onchain_context("0x" + "1" * 40, "eth", rpc_url="http://x", batch=boom)
    assert ctx["status"] == "unknown"
    rep = {"risk_score": 70.0, "admin_privileges": {"admin_vault_sweep": ["sweep"]}}
    assert onchain.adjusted_risk_score(rep, ctx) == (70.0, [])


def test_adjusted_score_discounts_clone_and_renounced_owner():
    from defi_risk import onchain
    rep = {"risk_score": 70.0, "functions": ["transfer"],
           "admin_privileges": {"upgradeable_proxy": ["delegatecall"],
                                "admin_vault_sweep": ["emergencyWithdraw"],
                                "owner_gated_functions": 3}}
    ctx = {"status": "ok", "owner_status": "renounced", "is_minimal_clone": True,
           "upgradeable": False, "proxy_admin": None}
    score, reasons = onchain.adjusted_risk_score(rep, ctx)
    assert score == 30.0 and len(reasons) == 2


def test_adjusted_score_keeps_controls_when_roles_exist():
    from defi_risk import onchain
    rep = {"risk_score": 35.0, "functions": ["grantRole", "pause"],
           "admin_privileges": {"pause_switch": ["pause"]}}
    ctx = {"status": "ok", "owner_status": "renounced", "is_minimal_clone": False,
           "upgradeable": None, "proxy_admin": None}
    assert onchain.adjusted_risk_score(rep, ctx)[0] == 35.0


def test_adjusted_score_keeps_real_upgrade_path():
    from defi_risk import onchain
    rep = {"risk_score": 20.0, "functions": [],
           "admin_privileges": {"upgradeable_proxy": ["upgradeTo"]}}
    ctx = {"status": "ok", "owner_status": "eoa", "is_minimal_clone": False,
           "upgradeable": None, "proxy_admin": None}
    assert onchain.adjusted_risk_score(rep, ctx)[0] == 20.0


def test_with_onchain_skips_local_files():
    from defi_risk import onchain
    out = onchain.with_onchain({"address": "Token.sol", "chain": "local", "risk_score": 15.0},
                               ctx_fn=lambda a, c: 1 / 0)
    assert out["adjusted_risk_score"] == 15.0 and out["onchain"] is None


def test_outcome_label_separates_price_collapse_from_liquidity_removal():
    from defi_risk import shadow
    assert shadow.outcome_label(-99.2, 8.06) == "price_collapse"      # sqrt(0.008) ~ 8.9%
    assert shadow.outcome_label(-99.33, 4.49) == "liquidity_removed"  # expected ~8.2%
    assert shadow.outcome_label(-99.99, 0.0) == "liquidity_removed"
    assert shadow.outcome_label(None, 5.0) == "severe_drop"
    assert shadow.outcome_label(-10.0, 80.0) == "ok"
    assert shadow.outcome_label(-10.0, 80.0, honeypot_changed=1) == "honeypot"
    assert shadow.outcome_label(None, None) is None


def test_save_audit_stores_onchain_and_migrates_old_table(tmp_path):
    import sqlite3
    from defi_risk import db
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE contract_audits (address TEXT NOT NULL, chain TEXT NOT NULL, name TEXT,"
                " is_verified INTEGER, yield_mechanism TEXT, risk_score REAL,"
                " admin_privileges_json TEXT, audited_at INTEGER NOT NULL,"
                " PRIMARY KEY (address, chain, audited_at))")
    old.commit()
    old.close()
    conn = db.connect(path)
    db.save_audit(conn, {"address": "0xabc", "chain": "bsc", "risk_score": 70.0,
                         "admin_privileges": {}, "audited_at": 1,
                         "onchain": {"status": "ok", "owner_status": "renounced"},
                         "adjusted_risk_score": 30.0})
    row = conn.execute("SELECT * FROM contract_audits").fetchone()
    assert row["adjusted_risk_score"] == 30.0 and "renounced" in row["onchain_json"]


def test_refresh_reaudits_rows_without_onchain(tmp_path):
    from defi_risk import db
    conn = db.connect(tmp_path / "r.db")
    db.save_audit(conn, {"address": "0x" + "a" * 40, "chain": "bsc", "risk_score": 70.0,
                         "admin_privileges": {}, "audited_at": 1})
    seen = []

    def audit(addr, chain):
        seen.append(addr)
        return {"address": addr, "chain": chain, "risk_score": 50.0, "admin_privileges": {},
                "onchain": {"status": "ok"}, "adjusted_risk_score": 30.0, "audited_at": 2}
    assert ls.refresh_audits_without_onchain(conn, audit, sleeper=lambda s: None) == 1
    assert ls.refresh_audits_without_onchain(conn, audit, sleeper=lambda s: None) == 0
    assert len(seen) == 1


def test_report_uses_adjusted_score_for_warnings():
    from defi_risk import report_pdf as rp
    audit = {"address": "0x" + "a" * 40, "chain": "bsc", "name": "T", "risk_score": 70.0,
             "adjusted_risk_score": 30.0, "admin_privileges_json": "{}",
             "onchain_json": '{"status": "ok", "owner_status": "renounced", "is_minimal_clone": true}'}
    pool = {"token_address": "0x" + "a" * 40, "chain": "bsc"}
    assert rp.high_risk_warnings([pool], [audit]) == []
    assert rp.score_text(audit) == "70 -> 30"
    assert rp.onchain_text(audit) == "renounced, clone"
    assert rp.onchain_text({"onchain_json": None}) == "not checked"


def test_radar_hides_protocols_without_a_real_listing_date(tmp_path):
    from defi_risk import report_pdf as rp
    path = tmp_path / "radar_age.db"
    rc = odb.connect(path)
    odb.upsert(rc, {"source": "defillama_protocols", "external_id": "augur",
                    "title": "New protocol listed: Augur", "url": "https://augur.net",
                    "url_verified": True, "published_at": None, "listed_at": None}, 45.0, [], now=NOW)
    odb.upsert(rc, {"source": "defillama_protocols", "external_id": "fresh",
                    "title": "New protocol listed: Fresh", "url": "https://fresh.example",
                    "url_verified": True, "published_at": NOW, "listed_at": NOW}, 45.0, [], now=NOW)
    rc.close()
    titles = [i["title"] for i in rp.radar_items(path, NOW)]
    assert "New protocol listed: Fresh" in titles
    assert "New protocol listed: Augur" not in titles


def test_outcome_label_locked_lp_is_price_collapse():
    from defi_risk import shadow
    assert shadow.outcome_label(-10.0, 5.0, 0) == "liquidity_removed"
    assert shadow.outcome_label(-10.0, 5.0, 0, lp_locked_pct=99.75) == "price_collapse"
    assert shadow.outcome_label(None, 5.0, 0, lp_locked_pct=99.75) == "price_collapse"
    assert shadow.outcome_label(None, 5.0, 1, lp_locked_pct=99.75) == "honeypot"
