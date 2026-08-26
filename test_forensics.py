"""
Forensic model tests.

Two kinds of test here, and the distinction matters:

  A. FORMULA tests use synthetic inputs chosen so the expected output can be
     computed by hand independently. This verifies the arithmetic, not the
     model's real-world validity.

  B. BEHAVIOUR tests verify that missing inputs SUPPRESS a score rather than
     silently defaulting to zero. This is the property that keeps the system
     honest, and it is the one most likely to regress during refactoring.

Run:  python -m psxwatch.test_forensics
"""

from .schema import Financials
from .forensics import (sloan_accruals, beneish_m, altman_z_em, piotroski_f,
                        run_all, summary_lines)
from .test_agp import AGP

PASS, FAIL = "PASS", "FAIL"
_results = []


def check(cond: bool, label: str):
    _results.append(cond)
    print(f"  [{PASS if cond else FAIL}] {label}")
    return cond


def approx(actual, expected, tol, label):
    ok = actual is not None and abs(actual - expected) <= tol
    shown = f"{actual:.5f}" if actual is not None else "None"
    _results.append(ok)
    print(f"  [{PASS if ok else FAIL}] {label:38} got {shown:>11}  want {expected:.5f}")
    return ok


# --------------------------------------------------------------------- Sloan

def test_sloan_formula():
    """
    Hand-computed: NI=100, OCF=40, TA=1000, prior TA=800 -> avg 900.
    12-month period so multiplier = 1.
    accrual = (100-40)/900 = 0.0666667
    """
    print("\nSloan — formula")
    f = Financials(months_in_period=12, net_income=100.0, ocf=40.0,
                   total_assets=1000.0, prior_total_assets=800.0, revenue=1.0)
    r = sloan_accruals(f)
    approx(r.score, 0.0666667, 1e-6, "accrual ratio")
    check(r.reliability == "high", "annual period -> reliability high")

    # Six-month version annualises the flow: (100-40)*2/900 = 0.133333
    f6 = Financials(months_in_period=6, net_income=100.0, ocf=40.0,
                    total_assets=1000.0, prior_total_assets=800.0, revenue=1.0)
    r6 = sloan_accruals(f6)
    approx(r6.score, 0.1333333, 1e-6, "6-month annualised accrual")
    check(r6.reliability == "medium", "interim -> reliability medium")
    check(any("annualised" in c for c in r6.caveats), "interim caveat present")


def test_sloan_agp():
    """AGP: NI 875.8, OCF -937.3, avg assets 21118 -> (1813.1*2)/21118 = 0.171712"""
    print("\nSloan — AGP H1 FY26")
    r = sloan_accruals(AGP)
    approx(r.score, 0.171712, 1e-5, "AGP annualised accrual ratio")
    check(r.score > 0.10, "fires POOR earnings quality threshold")
    check("POOR" in r.verdict, f"verdict: {r.verdict}")


# ------------------------------------------------------------------- Beneish

def test_beneish_formula():
    """
    Constructed so every index equals exactly 1.0 except TATA, which is 0.
    M = -4.84 + 0.920 + 0.528 + 0.404 + 0.892 + 0.115 - 0.172 + 0 - 0.327
      = -2.480
    Achieved by making both periods identical in every ratio.
    """
    print("\nBeneish — formula (all indices = 1, TATA = 0)")
    f = Financials(
        months_in_period=12,
        revenue=1000.0, prior_revenue=1000.0,
        trade_receivables=100.0, prior_trade_receivables=100.0,
        gross_profit=400.0, prior_gross_profit=400.0,
        total_assets=2000.0, prior_total_assets=2000.0,
        current_assets=800.0, prior_current_assets=800.0,
        ppe_net=900.0, prior_ppe_net=900.0,
        depreciation=100.0, prior_depreciation=100.0,
        admin_expenses=50.0, prior_admin_expenses=50.0,
        selling_marketing=100.0, prior_selling_marketing=100.0,
        current_liabilities=300.0, prior_current_liabilities=300.0,
        long_term_financing=200.0, prior_long_term_financing=200.0,
        net_income=150.0, ocf=150.0,   # TATA = 0
    )
    r = beneish_m(f)
    for k in ("DSRI", "GMI", "AQI", "SGI", "DEPI", "SGAI", "LVGI"):
        approx(r.components.get(k), 1.0, 1e-9, f"index {k}")
    approx(r.components.get("TATA"), 0.0, 1e-9, "index TATA")
    approx(r.score, -2.480, 1e-6, "M-score")
    check(r.score < -1.78, "not flagged (below -1.78 threshold)")


def test_beneish_flags_on_accruals():
    """
    Same base case but NI far exceeds OCF: TATA = (400-0)/2000 = 0.2
    M = -2.480 + 4.679*0.2 = -2.480 + 0.9358 = -1.5442  -> above -1.78, flagged.
    """
    print("\nBeneish — accrual-driven flag")
    f = Financials(
        months_in_period=12,
        revenue=1000.0, prior_revenue=1000.0,
        trade_receivables=100.0, prior_trade_receivables=100.0,
        gross_profit=400.0, prior_gross_profit=400.0,
        total_assets=2000.0, prior_total_assets=2000.0,
        current_assets=800.0, prior_current_assets=800.0,
        ppe_net=900.0, prior_ppe_net=900.0,
        depreciation=100.0, prior_depreciation=100.0,
        admin_expenses=50.0, prior_admin_expenses=50.0,
        selling_marketing=100.0, prior_selling_marketing=100.0,
        current_liabilities=300.0, prior_current_liabilities=300.0,
        long_term_financing=200.0, prior_long_term_financing=200.0,
        net_income=400.0, ocf=0.0,
    )
    r = beneish_m(f)
    approx(r.components.get("TATA"), 0.2, 1e-9, "TATA")
    approx(r.score, -1.5442, 1e-4, "M-score")
    check(r.score > -1.78, "correctly FLAGGED")
    check(any("not evidence of" in c or "false positives" in c for c in r.caveats),
          "carries false-positive caveat")


def test_beneish_suppressed_on_agp():
    print("\nBeneish — suppression on condensed interim")
    r = beneish_m(AGP)
    check(r.score is None, "score suppressed (AGP lacks PPE/depreciation)")
    check(r.reliability == "suppressed", "reliability = suppressed")
    check(len(r.missing) > 0, f"missing inputs listed: {r.missing[:3]}")


# -------------------------------------------------------------------- Altman

def test_altman_formula():
    """
    WC = 500-200 = 300, TA = 1000 -> X1 = 0.30
    RE 200/1000 -> X2 = 0.20
    PBT 100 + finance 20 = EBIT 120, annual -> X3 = 0.12
    Equity 600 / liabilities 400 -> X4 = 1.50
    Z = 3.25 + 6.56(.30) + 3.26(.20) + 6.72(.12) + 1.05(1.50)
      = 3.25 + 1.968 + 0.652 + 0.8064 + 1.575 = 8.2514
    """
    print("\nAltman Z\"-EM — formula")
    f = Financials(months_in_period=12, current_assets=500.0,
                   current_liabilities=200.0, total_assets=1000.0,
                   retained_earnings=200.0, pbt=100.0, finance_cost=20.0,
                   equity=600.0, total_liabilities=400.0, revenue=1.0)
    r = altman_z_em(f)
    approx(r.components.get("X1_wc_ta"), 0.30, 1e-9, "X1")
    approx(r.components.get("X2_re_ta"), 0.20, 1e-9, "X2")
    approx(r.components.get("X3_ebit_ta"), 0.12, 1e-9, "X3")
    approx(r.components.get("X4_eq_tl"), 1.50, 1e-9, "X4")
    approx(r.score, 8.2514, 1e-4, "Z-score")
    check("SAFE" in r.verdict, f"verdict: {r.verdict}")


def test_altman_sector_exclusion():
    print("\nAltman — sector exclusion")
    f = Financials(months_in_period=12, current_assets=500.0,
                   current_liabilities=200.0, total_assets=1000.0,
                   retained_earnings=200.0, pbt=100.0, equity=600.0,
                   total_liabilities=400.0, revenue=1.0)
    r = altman_z_em(f, sector="Bank")
    check(r.score is None, "suppressed for Bank")
    check("not applicable" in r.verdict, "verdict states inapplicability")


# ----------------------------------------------------------------- Piotroski

def test_piotroski_perfect():
    """All nine signals engineered to pass."""
    print("\nPiotroski — all signals passing")
    f = Financials(
        months_in_period=12, revenue=1200.0, prior_revenue=1000.0,
        gross_profit=500.0, prior_gross_profit=380.0,
        net_income=150.0, prior_net_income=90.0, ocf=200.0,
        total_assets=1000.0, prior_total_assets=980.0,
        current_assets=600.0, current_liabilities=200.0,
        prior_current_assets=500.0, prior_current_liabilities=250.0,
        long_term_financing=50.0, prior_long_term_financing=120.0,
        shares_issued_in_period=0.0,
    )
    r = piotroski_f(f)
    for k, v in r.components.items():
        check(v is True, f"signal {k}")
    approx(r.score, 9.0, 1e-9, "F-score")
    check("STRONG" in r.verdict, f"verdict: {r.verdict}")


def test_piotroski_agp():
    print("\nPiotroski — AGP H1 FY26")
    r = piotroski_f(AGP)
    c = r.components
    check(c["positive_roa"] is True, "positive ROA passes")
    check(c["positive_cfo"] is False, "negative CFO fails")
    check(c["cfo_exceeds_ni"] is False, "CFO < NI fails")
    check(c["liquidity_improved"] is False, "current ratio fell -> fails")
    check(c["margin_improved"] is False, "gross margin fell -> fails")
    print(f"       AGP F-score = {r.score} — {r.verdict}")


# ------------------------------------------------------------------ driver

def main():
    test_sloan_formula()
    test_sloan_agp()
    test_beneish_formula()
    test_beneish_flags_on_accruals()
    test_beneish_suppressed_on_agp()
    test_altman_formula()
    test_altman_sector_exclusion()
    test_piotroski_perfect()
    test_piotroski_agp()

    print("\n--- AGP forensic summary ---")
    for line in summary_lines(run_all(AGP, sector="Pharmaceuticals")):
        print("  " + line)

    passed, total = sum(_results), len(_results)
    print(f"\n{passed}/{total} checks passed")
    return passed == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if main() else 1)
