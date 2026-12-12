import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import share_cards as sc  # noqa: E402


def test_only_high_risk_rows_get_cards(tmp_path):
    rows = [{"riskLevel": "high", "riskScore": 55, "chain": "bsc",
             "tokenAddress": "0x" + "a" * 40, "reasons": ["hidden owner"]},
            {"riskLevel": "low", "riskScore": 0, "chain": "sol", "tokenAddress": "So11"}]
    names = sc.build_cards(rows, tmp_path)
    assert names == ["card-01.png"]
    assert (tmp_path / "card-01.png").exists()


def test_card_text_uses_only_row_data():
    t = sc.card_text({"riskLevel": "high", "riskScore": 55, "chain": "bsc",
                      "tokenAddress": "0x" + "b" * 40, "reasons": [], "outcome": "liquidity_removed"})
    assert t["verdict"] == "HIGH  55/100"
    assert "liquidity removed" in t["outcome"]
    assert "no red flags" in sc.card_text({"riskLevel": "high", "riskScore": 1, "chain": "eth",
                                           "tokenAddress": "0x" + "c" * 40})["why"]


def test_no_high_rows_means_no_cards(tmp_path):
    assert sc.build_cards([{"riskLevel": "low"}], tmp_path) == []
