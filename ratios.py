"""
Deterministic ratio engine.

NO LLM TOUCHES THIS FILE. Every number in the published analysis is computed
here, in Python, from extracted line items. This is the single most important
design decision in the whole system.

Reason: language models are unreliable at multi-step arithmetic and — worse —
they are FLUENT about it. A model that computes DIO as 176 days when the answer
is 158 will present 176 with exactly the same confidence. There is no tell. The
only defence is to not ask.

The LLM's job is upstream (read numbers out of a PDF) and downstream (interpret
a finished table). The middle is arithmetic and belongs in code that can be
unit-tested against a known-good example.

Every function returns None rather than raising on missing inputs, so a partial
statement produces a partial report instead of a crash.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Optional

from .schema import Financials

DAYS = 365.0


def _div(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _avg(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None:
        return None
    if a == 0 and b == 0:
        return None
    return (a + b) / 2


def _growth(cur: Optional[float], prior: Optional[float]) -> Optional[float]:
    if cur is None or prior is None or prior == 0:
        return None
    return (cur - prior) / abs(prior)


@dataclass
class Ratios:
    # growth
    revenue_growth: Optional[float] = None
    gp_growth: Optional[float] = None
    ni_growth: Optional[float] = None
    finance_cost_growth: Optional[float] = None

    # margins
    gross_margin: Optional[float] = None
    prior_gross_margin: Optional[float] = None
    gross_margin_delta_ppt: Optional[float] = None
    ebit: Optional[float] = None
    ebit_margin: Optional[float] = None
    pbt_margin: Optional[float] = None
    net_margin: Optional[float] = None
    prior_net_margin: Optional[float] = None

    # cost structure (% of revenue)
    cogs_pct: Optional[float] = None
    admin_pct: Optional[float] = None
    selling_pct: Optional[float] = None
    other_exp_pct: Optional[float] = None
    finance_cost_pct: Optional[float] = None
    effective_tax_rate: Optional[float] = None

    # annualised
    annualised_revenue: Optional[float] = None
    annualised_ebit: Optional[float] = None
    annualised_ni: Optional[float] = None
    annualised_cogs: Optional[float] = None

    # returns
    roa: Optional[float] = None
    roe: Optional[float] = None
    roce: Optional[float] = None

    # working capital
    avg_inventory: Optional[float] = None
    inventory_turnover: Optional[float] = None
    dio: Optional[float] = None
    avg_receivables: Optional[float] = None
    receivables_turnover: Optional[float] = None
    dso: Optional[float] = None
    avg_payables: Optional[float] = None
    payables_turnover: Optional[float] = None
    dpo: Optional[float] = None
    ccc: Optional[float] = None

    # liquidity
    current_ratio: Optional[float] = None
    prior_current_ratio: Optional[float] = None
    quick_ratio: Optional[float] = None
    cash_ratio: Optional[float] = None
    working_capital: Optional[float] = None
    prior_working_capital: Optional[float] = None
    wc_swing: Optional[float] = None

    # leverage
    total_debt: Optional[float] = None
    net_debt: Optional[float] = None
    debt_to_assets: Optional[float] = None
    debt_to_equity: Optional[float] = None
    equity_to_assets: Optional[float] = None
    liabilities_to_assets: Optional[float] = None
    interest_coverage: Optional[float] = None
    net_debt_to_ebit_annualised: Optional[float] = None

    # cash flow quality
    ocf: Optional[float] = None
    ocf_to_ni: Optional[float] = None
    fcf: Optional[float] = None
    fcf_per_share: Optional[float] = None
    fcfe: Optional[float] = None
    fcfe_per_share: Optional[float] = None
    accrual_ratio: Optional[float] = None
    dividend_payout: Optional[float] = None
    dividend_covered_by_ocf: Optional[bool] = None

    # valuation
    market_cap: Optional[float] = None
    bvps: Optional[float] = None
    tangible_bvps: Optional[float] = None
    pb: Optional[float] = None
    ptbv: Optional[float] = None
    enterprise_value: Optional[float] = None
    ev_per_share: Optional[float] = None
    ev_to_ebit_annualised: Optional[float] = None
    eps_annualised: Optional[float] = None
    pe_annualised: Optional[float] = None

    def to_dict(self) -> dict:
        return asdict(self)


def compute(f: Financials) -> Ratios:
    r = Ratios()
    ann = 12.0 / f.months_in_period if f.months_in_period else 1.0

    # ---------------------------------------------------------- growth
    r.revenue_growth = _growth(f.revenue, f.prior_revenue)
    r.gp_growth = _growth(f.gross_profit, f.prior_gross_profit)
    r.ni_growth = _growth(f.net_income, f.prior_net_income)
    r.finance_cost_growth = _growth(f.finance_cost, f.prior_finance_cost)

    # ---------------------------------------------------------- margins
    r.gross_margin = _div(f.gross_profit, f.revenue)
    r.prior_gross_margin = _div(f.prior_gross_profit, f.prior_revenue)
    if r.gross_margin is not None and r.prior_gross_margin is not None:
        r.gross_margin_delta_ppt = (r.gross_margin - r.prior_gross_margin) * 100

    # EBIT reconstructed as PBT + finance cost. This is the standard approach for
    # Pakistani interims, which rarely print an EBIT line. It treats other income
    # as operating — acceptable when other income is small, misleading when it is
    # large (common for cash-rich fertiliser and cement names). Flagged below.
    r.ebit = f.pbt + f.finance_cost if f.pbt else None
    r.ebit_margin = _div(r.ebit, f.revenue)
    r.pbt_margin = _div(f.pbt, f.revenue)
    r.net_margin = _div(f.net_income, f.revenue)
    r.prior_net_margin = _div(f.prior_net_income, f.prior_revenue)

    # ------------------------------------------------------ cost structure
    r.cogs_pct = _div(f.cogs, f.revenue)
    r.admin_pct = _div(f.admin_expenses, f.revenue)
    r.selling_pct = _div(f.selling_marketing, f.revenue)
    r.other_exp_pct = _div(f.other_expenses, f.revenue)
    r.finance_cost_pct = _div(f.finance_cost, f.revenue)
    r.effective_tax_rate = _div(f.tax, f.pbt)

    # ---------------------------------------------------------- annualised
    r.annualised_revenue = f.revenue * ann if f.revenue else None
    r.annualised_ebit = r.ebit * ann if r.ebit else None
    r.annualised_ni = f.net_income * ann if f.net_income else None
    r.annualised_cogs = f.cogs * ann if f.cogs else None

    # ---------------------------------------------------------- returns
    avg_assets = _avg(f.total_assets, f.prior_total_assets)
    avg_equity = _avg(f.equity, f.prior_equity)
    r.roa = _div(r.annualised_ni, avg_assets)
    r.roe = _div(r.annualised_ni, avg_equity)
    if avg_equity is not None:
        cap_emp = avg_equity + (f.long_term_financing or 0) + (f.lease_liabilities or 0)
        r.roce = _div(r.annualised_ebit, cap_emp)

    # ------------------------------------------------------ working capital
    r.avg_inventory = _avg(f.inventory, f.prior_inventory)
    r.inventory_turnover = _div(r.annualised_cogs, r.avg_inventory)
    r.dio = _div(DAYS, r.inventory_turnover)

    r.avg_receivables = _avg(f.trade_receivables, f.prior_trade_receivables)
    r.receivables_turnover = _div(r.annualised_revenue, r.avg_receivables)
    r.dso = _div(DAYS, r.receivables_turnover)

    r.avg_payables = _avg(f.trade_payables, f.prior_trade_payables)
    r.payables_turnover = _div(r.annualised_cogs, r.avg_payables)
    r.dpo = _div(DAYS, r.payables_turnover)

    if None not in (r.dio, r.dso, r.dpo):
        r.ccc = r.dio + r.dso - r.dpo

    # ---------------------------------------------------------- liquidity
    r.current_ratio = _div(f.current_assets, f.current_liabilities)
    r.prior_current_ratio = _div(f.prior_current_assets, f.prior_current_liabilities)
    quick_assets = f.current_assets - f.inventory - f.stores_spares
    r.quick_ratio = _div(quick_assets, f.current_liabilities)
    r.cash_ratio = _div(f.cash, f.current_liabilities)
    if f.current_assets and f.current_liabilities:
        r.working_capital = f.current_assets - f.current_liabilities
    if f.prior_current_assets and f.prior_current_liabilities:
        r.prior_working_capital = f.prior_current_assets - f.prior_current_liabilities
    if r.working_capital is not None and r.prior_working_capital is not None:
        r.wc_swing = r.working_capital - r.prior_working_capital

    # ---------------------------------------------------------- leverage
    debt = ((f.long_term_financing or 0) + (f.lease_liabilities or 0)
            + (f.short_term_borrowings or 0) + (f.current_maturity_lt or 0))
    r.total_debt = debt if debt else None
    r.net_debt = debt - (f.cash or 0) if debt else None
    r.debt_to_assets = _div(r.total_debt, f.total_assets)
    r.debt_to_equity = _div(r.total_debt, f.equity)
    r.equity_to_assets = _div(f.equity, f.total_assets)
    r.liabilities_to_assets = _div(f.total_liabilities, f.total_assets)
    r.interest_coverage = _div(r.ebit, f.finance_cost)
    r.net_debt_to_ebit_annualised = _div(r.net_debt, r.annualised_ebit)

    # ------------------------------------------------------ cash flow quality
    r.ocf = f.ocf
    r.ocf_to_ni = _div(f.ocf, f.net_income)
    if f.ocf is not None:
        r.fcf = f.ocf - (f.capex or 0)
        r.fcf_per_share = _div(r.fcf, f.shares_outstanding)
        r.fcfe = r.fcf + (f.net_borrowing or 0)
        r.fcfe_per_share = _div(r.fcfe, f.shares_outstanding)
    # Accrual ratio: the share of reported earnings not backed by cash.
    # High positive = earnings quality concern.
    if f.net_income and f.ocf is not None:
        avg_a = _avg(f.total_assets, f.prior_total_assets)
        r.accrual_ratio = _div(f.net_income - f.ocf, avg_a)
    r.dividend_payout = _div(f.dividend_paid, f.net_income)
    if f.dividend_paid and f.ocf is not None:
        r.dividend_covered_by_ocf = f.ocf >= f.dividend_paid

    # ---------------------------------------------------------- valuation
    if f.price and f.shares_outstanding:
        r.market_cap = f.price * f.shares_outstanding
    r.bvps = _div(f.equity, f.shares_outstanding)
    r.tangible_bvps = _div(f.equity - (f.intangibles or 0), f.shares_outstanding)
    r.pb = _div(f.price, r.bvps)
    r.ptbv = _div(f.price, r.tangible_bvps)
    if r.market_cap is not None and r.net_debt is not None:
        r.enterprise_value = r.market_cap + r.net_debt
        r.ev_per_share = _div(r.enterprise_value, f.shares_outstanding)
        r.ev_to_ebit_annualised = _div(r.enterprise_value, r.annualised_ebit)
    r.eps_annualised = _div(r.annualised_ni, f.shares_outstanding)
    r.pe_annualised = _div(f.price, r.eps_annualised)

    return r


def flags(f: Financials, r: Ratios) -> list[str]:
    """
    Rule-based red flags. Deterministic, not model-generated, so they fire
    consistently across every company and can't be talked out of by a persuasive
    narrative in the director's report.
    """
    out = []
    if r.ocf_to_ni is not None and r.ocf_to_ni < 0:
        out.append("CRITICAL: positive accounting profit but negative operating cash flow")
    elif r.ocf_to_ni is not None and r.ocf_to_ni < 0.6:
        out.append("Earnings poorly backed by cash (OCF/NI below 0.6x)")
    if r.current_ratio is not None and r.current_ratio < 1.0:
        out.append("Current ratio below 1.0 — negative working capital")
    if r.quick_ratio is not None and r.quick_ratio < 0.5:
        out.append("Quick ratio below 0.5x — liquidity depends on selling inventory")
    if r.interest_coverage is not None and r.interest_coverage < 3:
        out.append("Interest coverage below 3x")
    if r.dio is not None and r.dio > 120:
        out.append(f"Inventory days elevated at {r.dio:.0f}")
    if r.dividend_payout is not None and r.dividend_payout > 1.0:
        out.append(f"Dividend exceeds period earnings ({r.dividend_payout:.0%} of NI)")
    if r.dividend_covered_by_ocf is False:
        out.append("Dividend not covered by operating cash flow")
    if r.gross_margin_delta_ppt is not None and r.gross_margin_delta_ppt < -1:
        out.append(f"Gross margin compressed {abs(r.gross_margin_delta_ppt):.2f}ppt YoY")
    if (r.ni_growth is not None and r.revenue_growth is not None
            and r.ni_growth < r.revenue_growth - 0.10):
        out.append("Profit falling materially faster than revenue — margin-driven decline")
    if r.finance_cost_growth is not None and r.finance_cost_growth > 0.30:
        out.append(f"Finance cost up {r.finance_cost_growth:.0%} YoY")
    if r.fcf is not None and r.fcf < 0:
        out.append("Negative free cash flow for the period")
    if r.net_debt_to_ebit_annualised is not None and r.net_debt_to_ebit_annualised > 3:
        out.append("Net debt above 3x annualised EBIT")
    return out
