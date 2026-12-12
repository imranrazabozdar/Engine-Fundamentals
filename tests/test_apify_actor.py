import asyncio
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("actor_main", ROOT / "src" / "main.py")
actor_main = importlib.util.module_from_spec(spec)
spec.loader.exec_module(actor_main)

from defi_risk import contract_auditor  # noqa: E402

WETH = "0xC02aaA39b223FE8D0A0e5C4F27eAD9083C756Cc2"
KEY = "test-explorer-key-not-real"


def fake_report(score, privs, verified=True, name="Sample"):
    return {"name": name, "is_verified": verified, "risk_score": score,
            "yield_mechanism": "none_detected", "admin_privileges": privs,
            "functions": ["pause", "rescueTokens"], "audited_at": 1700000000,
            "address": WETH, "chain": "eth"}


def test_risk_level_thresholds_match_report_thresholds():
    assert actor_main.risk_level(0) == "low"
    assert actor_main.risk_level(14.9) == "low"
    assert actor_main.risk_level(15) == "medium"
    assert actor_main.risk_level(50) == "medium"
    assert actor_main.risk_level(50.1) == "high"


def test_record_maps_flags_proxy_and_sweep():
    rep = fake_report(55, {"upgradeable_proxy": ["delegatecall"],
                           "admin_vault_sweep": ["rescueTokens"],
                           "owner_gated_functions": 3,
                           "bounded_fee_setters": ["setFee"]}, verified=False)
    rec = actor_main.to_record(rep, "eth", WETH, include_raw=False)
    assert rec["riskLevel"] == "high"
    assert rec["flags"] == ["upgradeable_proxy", "admin_vault_sweep", "unverified_source"]
    assert rec["isUpgradeableProxy"] is True
    assert rec["hasAdminVaultSweep"] is True
    assert "rawFindings" not in rec
    assert rec["error"] is None
    assert "Not investment advice" in rec["summary"]


def test_clean_contract_has_no_flags():
    rec = actor_main.to_record(fake_report(0, {}), "eth", WETH, include_raw=True)
    assert rec["flags"] == [] and rec["isUpgradeableProxy"] is False
    assert rec["hasAdminVaultSweep"] is False
    assert rec["rawFindings"]["isVerified"] is True


def test_validate_rejects_bad_chain_and_address():
    valid, rejected = actor_main.validate([
        {"chain": "eth", "address": WETH},
        {"chain": "polygon", "address": WETH},
        {"chain": "base", "address": "0x1234"},
    ])
    assert valid == [("eth", WETH)]
    assert len(rejected) == 2
    assert all(r["error"] for r in rejected)


def test_validate_enforces_list_and_size_limits():
    with pytest.raises(ValueError):
        actor_main.validate([])
    with pytest.raises(ValueError):
        actor_main.validate([{"chain": "eth", "address": WETH}] * (actor_main.MAX_CONTRACTS + 1))


def test_redact_removes_key():
    assert KEY not in actor_main.redact(f"error at ...apikey={KEY}", KEY)


def test_engine_rules_unchanged_by_wrapper():
    # The Actor must not alter the engine's weights or thresholds.
    assert contract_auditor.WEIGHTS["upgradeable_proxy"] == 20
    assert contract_auditor.WEIGHTS["admin_vault_sweep"] == 20


def test_dry_run_end_to_end(tmp_path, monkeypatch):
    storage = tmp_path / "storage"
    (storage / "key_value_stores" / "default").mkdir(parents=True)
    (storage / "key_value_stores" / "default" / "INPUT.json").write_text(json.dumps({
        "contracts": [
            {"chain": "eth", "address": WETH},
            {"chain": "base", "address": "0x0000000000000000000000000000000000000001"},
            {"chain": "polygon", "address": WETH},
        ],
        "includeRawFindings": False,
    }))
    monkeypatch.setenv("APIFY_LOCAL_STORAGE_DIR", str(storage))
    monkeypatch.setenv("ETHERSCAN_API_KEY", KEY)
    monkeypatch.setattr(actor_main, "PACING_SECONDS", 0)

    def fake_audit(address, chain, file=None, api_key=None):
        assert api_key == KEY
        if address.endswith("0001"):
            raise RuntimeError(f"explorer error: NOTOK apikey={api_key}")
        return fake_report(55, {"upgradeable_proxy": ["delegatecall"]}, name="WETH9")

    monkeypatch.setattr(contract_auditor, "audit_contract", fake_audit)
    monkeypatch.setattr(actor_main, "ONCHAIN_FN", lambda a, c: {"status": "unknown"})
    monkeypatch.setattr(actor_main, "GOPLUS_FN", lambda a, c: None)
    with pytest.raises(SystemExit) as exit_info:  # the SDK exits the process after a run
        asyncio.run(actor_main.main())
    assert exit_info.value.code == 0

    dataset_files = [f for f in (storage / "datasets" / "default").glob("*.json")
                     if not f.name.startswith("__")]  # skip SDK metadata files
    records = []
    for f in dataset_files:
        data = json.loads(f.read_text())
        records.extend(data if isinstance(data, list) else [data])
    assert len(records) == 3
    by_addr = {r["address"]: r for r in records}
    assert by_addr[WETH]["riskScore"] == 55
    assert by_addr[WETH]["riskLevel"] == "high"
    assert by_addr[WETH]["isUpgradeableProxy"] is True
    assert "rawFindings" not in by_addr[WETH]
    failed = [r for r in records if r["error"]]
    assert len(failed) == 2
    assert all(KEY not in r["error"] for r in failed)
    rejected = [r for r in failed if r["chain"] == "polygon"]
    assert len(rejected) == 1


def test_explorer_key_comes_from_environment_without_env_file(monkeypatch, tmp_path):
    # Inside the Actor container there is no .env file; the key must come from the environment.
    from defi_risk import env
    assert env.load_env_file(tmp_path / "missing.env") == 0  # missing file is not an error
    monkeypatch.setenv("ETHERSCAN_API_KEY", KEY)
    seen = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"status": "1", "message": "OK", "result": [
                {"SourceCode": "contract X {}", "ContractName": "X", "ABI": "[]"}]}

    def fake_get(url, params=None, timeout=None):
        seen["apikey"] = params["apikey"]
        seen["chainid"] = params["chainid"]
        return _Resp()

    monkeypatch.setattr(contract_auditor.requests, "get", fake_get)
    rep = contract_auditor.audit_contract(WETH, "base")
    assert seen == {"apikey": KEY, "chainid": 8453}
    assert rep["is_verified"] is True


def test_missing_key_gives_clear_error(monkeypatch):
    monkeypatch.delenv("ETHERSCAN_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ETHERSCAN_API_KEY is not set"):
        contract_auditor.audit_contract(WETH, "eth")


ACTOR_DIR = ROOT / ".actor"
ALLOWED_EDITORS = {
    "string": {"textfield", "textarea", "javascript", "python", "select", "datepicker", "fileupload", "hidden"},
    "boolean": {"checkbox", "number", "hidden"},
    "array": {"json", "requestListSources", "pseudoUrls", "globs", "keyValue", "stringList",
              "fileupload", "select", "schemaBased", "hidden"},
    "object": {"json", "proxy", "schemaBased", "hidden"},
}


def test_input_schema_follows_apify_spec():
    schema = json.loads((ACTOR_DIR / "input_schema.json").read_text())
    assert schema["type"] == "object" and schema["schemaVersion"] == 1
    assert schema["title"]
    for name, prop in schema["properties"].items():
        assert prop.get("title"), f"{name}: title required"
        assert prop.get("description"), f"{name}: description required"
        assert prop["type"] in ALLOWED_EDITORS, f"{name}: unsupported type"
        assert prop.get("editor") in ALLOWED_EDITORS[prop["type"]], f"{name}: editor invalid for type"
        assert "patternKey" not in prop and "patternValue" not in prop, f"{name}: deprecated key"
    contracts = schema["properties"]["contracts"]
    for name, sub in contracts["items"]["properties"].items():
        assert sub.get("title"), f"items.{name}: title required"
        assert sub.get("description"), f"items.{name}: description required"
    assert contracts["editor"] == "json"
    assert contracts["minItems"] == 1 and contracts["maxItems"] == 25
    chains = set(contracts["items"]["properties"]["chain"]["enum"])
    assert chains == set(contract_auditor.CHAINS) | {"sol"}
    for item in contracts["prefill"]:
        assert item["chain"] in chains
        assert ADDRESS_RE_TEST.match(item["address"])
    assert schema["properties"]["includeRawFindings"]["editor"] == "checkbox"
    assert schema["properties"]["includeRawFindings"]["default"] is True


ADDRESS_RE_TEST = __import__("re").compile(r"^0x[0-9a-fA-F]{40}$")


def test_actor_and_dataset_manifests_follow_spec():
    actor = json.loads((ACTOR_DIR / "actor.json").read_text())
    assert actor["actorSpecification"] == 1
    assert actor["name"] and actor["version"]
    assert (ACTOR_DIR / actor["input"]).is_file()
    assert (ACTOR_DIR / actor["storages"]["dataset"]).is_file()
    assert (ACTOR_DIR / actor["dockerfile"]).resolve().is_file()
    dataset = json.loads((ACTOR_DIR / "dataset_schema.json").read_text())
    assert dataset["actorSpecification"] == 1
    assert isinstance(dataset["fields"], dict) and dataset["fields"]["type"] == "object"
    assert dataset["views"]
    for view in dataset["views"].values():
        assert view["title"]
        assert view["transformation"]["fields"]
        assert view["display"]["component"] == "table"
        for fmt in view["display"].get("properties", {}).values():
            assert set(fmt) <= {"label", "format"}


def test_output_schema_follows_apify_spec():
    actor = json.loads((ACTOR_DIR / "actor.json").read_text())
    assert actor["output"] == "./output_schema.json"
    output = json.loads((ACTOR_DIR / actor["output"]).read_text())
    assert output["actorOutputSchemaVersion"] == 1
    assert output["title"]
    assert output["properties"]["results"]["template"] == "{{links.apiDefaultDatasetUrl}}/items"


def test_empty_input_falls_back_to_default_contract(tmp_path):
    # Runs in a separate process: the Apify SDK keeps storage state per process.
    import os, subprocess, sys
    storage = tmp_path / "storage"
    (storage / "key_value_stores" / "default").mkdir(parents=True)
    (storage / "key_value_stores" / "default" / "INPUT.json").write_text("{}")
    script = tmp_path / "run_actor.py"
    script.write_text(
        "import asyncio, importlib.util, json, sys\n"
        "from defi_risk import contract_auditor\n"
        "seen = []\n"
        "def fake(address, chain, file=None, api_key=None):\n"
        "    seen.append([chain, address])\n"
        "    return {'name': 'WETH9', 'is_verified': True, 'risk_score': 0, 'yield_mechanism': 'none_detected',\n"
        "            'admin_privileges': {}, 'functions': [], 'audited_at': 1}\n"
        "contract_auditor.audit_contract = fake\n"
        f"spec = importlib.util.spec_from_file_location('m', {str(ROOT / 'src' / 'main.py')!r})\n"
        "m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m)\n"
        "m.PACING_SECONDS = 0\n"
        "m.ONCHAIN_FN = lambda a, c: {'status': 'unknown'}\n"
        "m.GOPLUS_FN = lambda a, c: None\n"
        "try:\n    asyncio.run(m.main())\n"
        "except SystemExit as e:\n    print(json.dumps({'code': e.code, 'seen': seen}))\n")
    env = {**os.environ, "APIFY_LOCAL_STORAGE_DIR": str(storage),
           "ETHERSCAN_API_KEY": KEY, "PYTHONPATH": str(ROOT)}
    out = subprocess.run([sys.executable, str(script)], env=env, capture_output=True,
                         text=True, timeout=120)
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert result == {"code": 0, "seen": [["eth", WETH]]}


def test_schema_default_matches_prefill():
    schema = json.loads((ACTOR_DIR / "input_schema.json").read_text())
    c = schema["properties"]["contracts"]
    assert c["default"] == c["prefill"]
    assert actor_main.DEFAULT_CONTRACTS == c["default"]


def test_record_includes_onchain_adjustment():
    rep = fake_report(70, {"upgradeable_proxy": ["delegatecall"],
                           "admin_vault_sweep": ["emergencyWithdraw"]})
    rep.update({"onchain": {"status": "ok", "owner_status": "renounced",
                            "is_minimal_clone": True, "upgradeable": False},
                "adjusted_risk_score": 30.0,
                "adjustment_reasons": ["minimal clone: logic cannot be upgraded"]})
    rec = actor_main.to_record(rep, "bsc", WETH, include_raw=False)
    assert rec["riskScore"] == 70 and rec["riskLevel"] == "high"
    assert rec["adjustedRiskScore"] == 30 and rec["adjustedRiskLevel"] == "medium"
    assert rec["ownerStatus"] == "renounced" and rec["isMinimalClone"] is True
    assert rec["onchainUpgradeable"] is False
    assert "After on-chain checks: 30/100" in rec["summary"]


def test_unknown_onchain_keeps_static_score():
    rec = actor_main.to_record(fake_report(55, {"upgradeable_proxy": ["upgradeTo"]}),
                               "eth", WETH, include_raw=False)
    assert rec["adjustedRiskScore"] == 55 and rec["ownerStatus"] == "unknown"
    assert rec["isMinimalClone"] is None


def test_market_signals_raise_overall_score():
    from defi_risk import market_signals as ms
    record = {"adjustedRiskScore": 30.0}
    entry = {"hidden_owner": "1", "owner_change_balance": "1", "buy_tax": "0", "sell_tax": "0",
             "dex": [{"pair": "0xPool"}],
             "holders": [{"address": "0xpool", "percent": "0.97", "is_locked": 0},
                         {"address": "0xa", "percent": "0.02", "is_locked": 0}]}
    market = ms.evm_signals(entry)
    assert market["holderConcentrationPct"] == 2.0  # pool excluded
    assert "hidden_owner" in market["flags"] and "owner_can_change_balance" in market["flags"]
    out = actor_main.add_market(record, market)
    assert out["overallRiskScore"] == 85.0 and out["overallRiskLevel"] == "high"


def test_unknown_market_keeps_adjusted_score():
    from defi_risk import market_signals as ms
    out = actor_main.add_market({"adjustedRiskScore": 0.0}, ms.evm_signals(None))
    assert out["overallRiskScore"] == 0.0 and out["marketSignalsStatus"] == "unknown"


def test_solana_issuer_controls_are_context_not_score(monkeypatch):
    monkeypatch.setattr(actor_main, "RUGCHECK_FN", lambda m: {"risks": [], "score_normalised": 1})
    monkeypatch.setattr(actor_main, "SOL_MINT_FN",
                        lambda m: {"mint_authority": "X", "freeze_authority": "Y"})
    rec = actor_main.solana_record("EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v")
    assert rec["overallRiskScore"] == 0 and rec["overallRiskLevel"] == "low"
    assert rec["issuerControls"] == ["mint_authority", "freeze_authority"]
    assert rec["error"] is None


def test_solana_rugcheck_danger_scores(monkeypatch):
    monkeypatch.setattr(actor_main, "RUGCHECK_FN", lambda m: {"risks": [
        {"name": "Low Liquidity", "level": "danger", "value": "$165"},
        {"name": "Top 10 holders high ownership", "level": "danger"}], "lpLockedPct": 99.75})
    monkeypatch.setattr(actor_main, "SOL_MINT_FN", lambda m: None)
    rec = actor_main.solana_record("PwHLtU1111111111111111111111111111111111111")
    assert rec["overallRiskScore"] == 40 and rec["lpLockedPct"] == 99.75


def test_validate_accepts_solana_mint():
    valid, rejected = actor_main.validate([{"chain": "sol", "address": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"},
                                           {"chain": "sol", "address": "0xbad"}])
    assert len(valid) == 1 and len(rejected) == 1
