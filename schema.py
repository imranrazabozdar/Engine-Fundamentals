"""
Financial statement schema.

Every field is a raw line item as reported, in PKR millions. No derived values
live here — derivation happens in ratios.py where it can be unit-tested.

`prior_*` fields hold the comparative period the company itself prints alongside
(same period last year for P&L, previous balance sheet date for BS). Pakistani
interim accounts always print both, which is what makes YoY and averaging
possible from a single document.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Optional


@dataclass
class Financials:
    # ---- identity
    ticker: str = ""
    company: str = ""
    period_label: str = ""          # e.g. "H1 FY26"
    period_end: str = ""            # ISO date
    months_in_period: int = 6       # 3, 6, 9 or 12 — drives annualisation
    basis: str = "unconsolidated"   # unconsolidated | consolidated
    units_millions: float = 1.0     # multiplier if statement is in '000s etc.
    audited: bool = False

    # ---- income statement (current period)
    revenue: float = 0.0
    cogs: float = 0.0
    gross_profit: float = 0.0
    admin_expenses: float = 0.0
    selling_marketing: float = 0.0
    other_expenses: float = 0.0
    other_income: float = 0.0
    finance_cost: float = 0.0
    pbt: float = 0.0
    tax: float = 0.0
    net_income: float = 0.0
    eps: Optional[float] = None

    # ---- income statement (prior comparative)
    prior_revenue: float = 0.0
    prior_cogs: float = 0.0
    prior_gross_profit: float = 0.0
    prior_finance_cost: float = 0.0
    prior_pbt: float = 0.0
    prior_tax: float = 0.0
    prior_net_income: float = 0.0

    # ---- balance sheet (current)
    cash: float = 0.0
    inventory: float = 0.0
    stores_spares: float = 0.0
    trade_receivables: float = 0.0
    current_assets: float = 0.0
    total_assets: float = 0.0
    intangibles: float = 0.0        # incl. goodwill, for tangible book value

    trade_payables: float = 0.0
    short_term_borrowings: float = 0.0
    current_maturity_lt: float = 0.0
    current_liabilities: float = 0.0
    long_term_financing: float = 0.0
    lease_liabilities: float = 0.0
    total_liabilities: float = 0.0
    equity: float = 0.0

    # ---- balance sheet (prior date, for averaging)
    prior_inventory: float = 0.0
    prior_trade_receivables: float = 0.0
    prior_trade_payables: float = 0.0
    prior_current_assets: float = 0.0
    prior_current_liabilities: float = 0.0
    prior_total_assets: float = 0.0
    prior_equity: float = 0.0

    # ---- fields required by the forensic models (Beneish / Altman / Piotroski)
    # These are frequently absent from condensed interims. Every consumer must
    # degrade gracefully to None rather than assuming zero, because a zero here
    # silently corrupts a score instead of suppressing it.
    retained_earnings: float = 0.0
    ppe_net: float = 0.0                 # property, plant & equipment, net
    depreciation: float = 0.0            # depreciation + amortisation for period
    securities_investments: float = 0.0  # non-current investments/securities

    prior_ppe_net: float = 0.0
    prior_depreciation: float = 0.0
    prior_admin_expenses: float = 0.0
    prior_selling_marketing: float = 0.0
    prior_long_term_financing: float = 0.0
    prior_short_term_borrowings: float = 0.0
    prior_current_maturity_lt: float = 0.0
    prior_lease_liabilities: float = 0.0
    prior_total_liabilities: float = 0.0
    prior_ocf: float = 0.0
    prior_cash: float = 0.0
    prior_securities_investments: float = 0.0

    shares_issued_in_period: float = 0.0  # new equity raised (Piotroski signal 7)

    # ---- cash flow
    ocf: float = 0.0                # net cash from/(used in) operating activities
    capex: float = 0.0              # positive number = outflow
    net_borrowing: float = 0.0      # negative = net repayment
    dividend_paid: float = 0.0
    treasury_purchased: float = 0.0

    # ---- market
    shares_outstanding: float = 0.0  # millions
    price: float = 0.0

    # ---- extraction provenance
    source_url: str = ""
    extraction_notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- validation

def validate(f: Financials) -> list[str]:
    """
    Arithmetic consistency checks against the statement's own internal logic.

    These are the difference between a pipeline you can trust and one that
    silently mis-reads a number. An LLM reading a PDF table will occasionally
    grab the wrong column (prior year instead of current) or drop a digit. These
    checks catch most of it because real financial statements must foot.

    Returns a list of problems. Empty list = passed.
    """
    p: list[str] = []
    tol = 0.015  # 1.5% tolerance for rounding

    def near(a: float, b: float, label: str) -> None:
        if b == 0 and a == 0:
            return
        base = max(abs(a), abs(b), 1e-9)
        if abs(a - b) / base > tol:
            p.append(f"{label}: {a:,.1f} vs {b:,.1f} (off {abs(a-b)/base:.1%})")

    # P&L must foot
    if f.revenue and f.cogs:
        near(f.gross_profit, f.revenue - f.cogs, "gross_profit != revenue - cogs")
    if f.pbt and f.tax:
        near(f.net_income, f.pbt - f.tax, "net_income != pbt - tax")

    # Balance sheet must balance
    if f.total_assets:
        near(f.total_assets, f.total_liabilities + f.equity,
             "total_assets != liabilities + equity")

    # Containment checks
    if f.current_assets > f.total_assets > 0:
        p.append("current_assets exceeds total_assets")
    if f.inventory > f.current_assets > 0:
        p.append("inventory exceeds current_assets")
    if f.cash > f.current_assets > 0:
        p.append("cash exceeds current_assets")
    if f.short_term_borrowings > f.current_liabilities > 0:
        p.append("short_term_borrowings exceeds current_liabilities")

    # Sanity
    if f.revenue <= 0:
        p.append("revenue is zero or negative — extraction likely failed")
    if f.months_in_period not in (3, 6, 9, 12):
        p.append(f"months_in_period={f.months_in_period} is not a reporting period")
    if f.shares_outstanding <= 0:
        p.append("shares_outstanding missing — per-share metrics unavailable")

    # Column-swap detector: identical current and prior revenue is almost always
    # the model reading the same column twice.
    if f.revenue and f.revenue == f.prior_revenue:
        p.append("revenue == prior_revenue exactly — suspected column duplication")

    return p
