"""
Golden-reference test: AGP Limited H1 FY26.

This is the regression test for the whole arithmetic layer. The expected values
are taken from a published analyst breakdown of the same statement. If a change
to ratios.py breaks any assertion here, the change is wrong.

Run:  python -m psxwatch.test_agp
"""

from .schema import Financials, validate
from .ratios import compute, flags

AGP = Financials(
    ticker="AGP", company="AGP Limited",
    period_label="H1 FY26", period_end="2026-06-30",
    months_in_period=6, basis="unconsolidated",

    revenue=9133.6, cogs=4866.0, gross_profit=4267.0,
    admin_expenses=292.8, selling_marketing=2167.0, other_expenses=153.8,
    finance_cost=319.2, pbt=1360.2, tax=484.3, net_income=875.8,

    prior_revenue=9085.0, prior_gross_profit=4366.0,
    prior_finance_cost=217.3, prior_net_income=1088.0,

    cash=291.4, inventory=5023.7, stores_spares=19.3,
    trade_receivables=1582.7, current_assets=7868.8,
    total_assets=21797.0, intangibles=5425.0,

    trade_payables=2206.4, short_term_borrowings=5546.0,
    current_maturity_lt=692.5, current_liabilities=8563.3,
    long_term_financing=628.9, lease_liabilities=336.2,
    total_liabilities=9928.0, equity=11869.0,

    prior_inventory=4357.9, prior_trade_receivables=1262.5,
    prior_trade_payables=3040.8,
    prior_current_assets=7500.0, prior_current_liabilities=6576.5,
    prior_total_assets=20439.0, prior_equity=12917.0,

    ocf=-937.3, capex=428.5, net_borrowing=-463.3,
    dividend_paid=1680.0, treasury_purchased=243.8,

    shares_outstanding=280.0, price=172.95,
)


def approx(actual, expected, tol, label):
    ok = actual is not None and abs(actual - expected) <= tol
    mark = "PASS" if ok else "FAIL"
    shown = f"{actual:,.4f}" if actual is not None else "None"
    print(f"  [{mark}] {label:34} got {shown:>14}  want {expected:,.4f}")
    return ok


def main():
    print("Validation checks on extracted statement:")
    for p in validate(AGP):
        print("  ! ", p)
    print("  (none)" if not validate(AGP) else "")

    r = compute(AGP)
    print("\nGolden-reference comparison — AGP H1 FY26\n")
    results = [
        approx(r.revenue_growth,        0.00535,  0.0002, "revenue growth"),
        approx(r.gp_growth,            -0.02268,  0.0005, "gross profit growth"),
        approx(r.gross_margin,          0.46718,  0.0005, "gross margin"),
        approx(r.prior_gross_margin,    0.48057,  0.0005, "prior gross margin"),
        approx(r.gross_margin_delta_ppt, -1.339,  0.02,   "GM delta (ppt)"),
        approx(r.cogs_pct,              0.53276,  0.0005, "COGS % of revenue"),
        approx(r.admin_pct,             0.03206,  0.0005, "admin % of revenue"),
        approx(r.selling_pct,           0.23726,  0.0005, "marketing % of revenue"),
        approx(r.ebit,               1679.4,      1.0,    "EBIT"),
        approx(r.ebit_margin,           0.18387,  0.0005, "EBIT margin"),
        approx(r.annualised_ebit,    3358.8,      2.0,    "annualised EBIT"),
        approx(r.finance_cost_pct,      0.03495,  0.0005, "finance cost % of revenue"),
        approx(r.interest_coverage,     5.2612,   0.01,   "interest coverage"),
        approx(r.pbt_margin,            0.14892,  0.0005, "PBT margin"),
        approx(r.net_margin,            0.09589,  0.0005, "net margin"),
        approx(r.ni_growth,            -0.19504,  0.001,  "net income growth"),
        approx(r.effective_tax_rate,    0.35605,  0.0005, "effective tax rate"),
        approx(r.annualised_ni,      1751.6,      1.0,    "annualised net income"),
        approx(r.roa,                   0.08294,  0.0005, "ROA"),
        approx(r.roe,                   0.14134,  0.0005, "ROE"),
        approx(r.avg_inventory,      4690.8,      1.0,    "average inventory"),
        approx(r.annualised_cogs,    9732.0,      2.0,    "annualised COGS"),
        approx(r.inventory_turnover,    2.0747,   0.005,  "inventory turnover"),
        approx(r.dio,                 175.93,     0.6,    "DIO (days)"),
        approx(r.avg_receivables,    1422.6,      1.0,    "average receivables"),
        approx(r.receivables_turnover, 12.8407,   0.02,   "receivables turnover"),
        approx(r.dso,                  28.43,     0.15,   "DSO (days)"),
        approx(r.avg_payables,       2623.6,      1.0,    "average payables"),
        approx(r.payables_turnover,     3.7095,   0.01,   "payables turnover"),
        approx(r.dpo,                  98.40,     0.4,    "DPO (days)"),
        approx(r.ccc,                 105.96,     0.8,    "cash conversion cycle"),
        approx(r.current_ratio,         0.91889,  0.0005, "current ratio"),
        approx(r.quick_ratio,           0.33006,  0.0005, "quick ratio"),
        approx(r.cash_ratio,            0.03403,  0.0005, "cash ratio"),
        approx(r.working_capital,    -694.5,      1.0,    "working capital"),
        approx(r.total_debt,         7203.6,      1.0,    "total debt"),
        approx(r.net_debt,           6912.2,      1.0,    "net debt"),
        approx(r.debt_to_assets,        0.33049,  0.0005, "debt / assets"),
        approx(r.debt_to_equity,        0.60693,  0.0005, "debt / equity"),
        approx(r.equity_to_assets,      0.54453,  0.0005, "equity / assets"),
        approx(r.ocf_to_ni,            -1.07023,  0.001,  "OCF / NI"),
        approx(r.fcf,               -1365.8,      1.0,    "free cash flow"),
        approx(r.fcf_per_share,        -4.8779,   0.005,  "FCF per share"),
        approx(r.fcfe,              -1829.1,      1.0,    "FCFE"),
        approx(r.fcfe_per_share,       -6.5325,   0.005,  "FCFE per share"),
        approx(r.dividend_payout,       1.91824,  0.002,  "dividend / net income"),
        approx(r.bvps,                 42.3893,   0.005,  "book value per share"),
        approx(r.pb,                    4.0800,   0.005,  "P/B"),
        approx(r.tangible_bvps,        23.0143,   0.01,   "tangible BVPS"),
        approx(r.ptbv,                  7.5147,   0.01,   "P/TBV"),
        approx(r.market_cap,        48426.0,      1.0,    "market cap"),
        approx(r.enterprise_value,  55338.2,      2.0,    "enterprise value"),
        approx(r.ev_per_share,        197.6364,   0.02,   "EV per share"),
    ]
    passed, total = sum(results), len(results)
    print(f"\n{passed}/{total} checks passed")

    print("\nDeterministic red flags fired:")
    for fl in flags(AGP, r):
        print("  -", fl)

    return passed == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if main() else 1)
