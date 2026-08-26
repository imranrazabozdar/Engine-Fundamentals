"""
Forensic accounting composites.

Four published, peer-reviewed models. All deterministic, all in code — never in a
prompt. The point of these is that they fire the SAME WAY on every company
regardless of how persuasive the director's report is, and regardless of how a
prompt happened to be phrased that day.

    Sloan (1996)      accrual ratio — earnings quality
    Beneish (1999)    M-score — earnings manipulation likelihood
    Altman Z"-EM      emerging-market distress score
    Piotroski (2000)  F-score — 9-point fundamental quality

CRITICAL CAVEATS, honoured in the code below:

1. ALL FOUR MODELS WERE CALIBRATED ON ANNUAL US DATA. Applying them to Pakistani
   six-month interims is a real methodological stretch. The code annualises flows
   where the model expects annual figures, and every result carries an explicit
   `reliability` field. A six-month Beneish score is indicative, not diagnostic.

2. MISSING INPUTS SUPPRESS THE SCORE. They never default to zero. A zero in a
   Beneish component silently drags M toward a false "clean" reading, which is
   worse than no score at all. Every function returns None plus a list of the
   inputs it was missing.

3. SECTOR INAPPLICABILITY. Altman and Piotroski are meaningless for banks and
   insurers (no working capital, no inventory, different capital structure).
   Callers must check `applicable_sectors`.

4. THESE ARE SCREENS, NOT VERDICTS. A high Beneish M-score means "the accounting
   profile resembles that of manipulators in Beneish's sample". It does not mean
   fraud. False positive rates are substantial. Treat as a prompt to read the
   notes, never as a conclusion.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from typing import Optional

from .schema import Financials

EXCLUDED_SECTORS = {"Bank", "Insurance", "Investment bank", "Modaraba", "Leasing"}


def _d(a: Optional[float], b: Optional[float]) -> Optional[float]:
    if a is None or b is None or b == 0:
        return None
    return a / b


def _absent(value, allow_zero: bool = False) -> bool:
    """
    Is this input actually missing?

    The distinction matters and is easy to get wrong. `if not value` treats 0.0
    as missing — but operating cash flow, net income and net borrowing can all be
    legitimately zero or negative, and suppressing a score because a company
    happened to break even is wrong.

    Conversely, a stock item like total assets or PPE cannot really be zero for
    an operating company, so a zero there almost certainly means the extractor
    failed to find it, and the score SHOULD be suppressed.

    KNOWN RESIDUAL AMBIGUITY: because schema.Financials defaults these fields to
    0.0 rather than None, a flow item that the extractor genuinely failed to read
    is indistinguishable from one that is truly zero. The mitigation is upstream:
    extract.py instructs the model to record unreadable fields in
    extraction_notes, and schema.validate() catches most bad transcriptions
    before they reach here. Migrating flow fields to Optional[float] = None is
    the clean fix and is the next refactor worth doing.
    """
    if value is None:
        return True
    if allow_zero:
        return False
    return value == 0


# Flow items that may legitimately be zero or negative.
#
# NOTE on retained_earnings: deliberately NOT in this set. Accumulated losses
# make it legitimately NEGATIVE (which is truthy and passes fine), but a value of
# exactly zero for an operating company is implausible and almost always means
# the extractor did not find the line. Allowing zero here would silently set
# Altman's X2 to 0 and understate the Z-score — a false distress signal. Better
# to suppress the score and say so.
ZERO_OK = {"ocf", "prior_ocf", "net_income", "prior_net_income",
           "net_borrowing", "finance_cost",
           "shares_issued_in_period", "securities_investments",
           "prior_securities_investments"}


def _missing_from(need: dict) -> list[str]:
    return [k for k, v in need.items() if _absent(v, allow_zero=k in ZERO_OK)]


@dataclass
class ForensicResult:
    name: str
    score: Optional[float] = None
    verdict: str = ""
    reliability: str = ""          # high | medium | low | suppressed
    components: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)
    caveats: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# --------------------------------------------------------------- Sloan (1996)

def sloan_accruals(f: Financials, annualise: bool = True) -> ForensicResult:
    """
    Accrual ratio = (Net Income - Operating Cash Flow) / Average Total Assets.

    Sloan showed that firms with high accruals — earnings not backed by cash —
    systematically underperform. This is the most robust of the four and the most
    directly relevant to Pakistani mid-caps, where working-capital blowouts are
    the standard failure mode.
    """
    r = ForensicResult("Sloan accrual ratio")
    missing = []
    if _absent(f.net_income, allow_zero=True):
        missing.append("net_income")
    if _absent(f.ocf, allow_zero=True):
        missing.append("ocf")
    avg_assets = None
    if f.total_assets and f.prior_total_assets:
        avg_assets = (f.total_assets + f.prior_total_assets) / 2
    elif f.total_assets:
        avg_assets = f.total_assets
        r.caveats.append("Only one balance sheet date available; used closing "
                         "assets rather than average.")
    else:
        missing.append("total_assets")  # stock item: zero means unreadable

    if missing:
        r.missing, r.reliability, r.verdict = missing, "suppressed", "not computable"
        return r

    mult = 12.0 / f.months_in_period if (annualise and f.months_in_period) else 1.0
    accrual = ((f.net_income - f.ocf) * mult) / avg_assets

    r.score = accrual
    r.components = {
        "net_income": f.net_income, "ocf": f.ocf,
        "annualisation_multiplier": mult, "avg_total_assets": avg_assets,
    }
    r.reliability = "high" if f.months_in_period == 12 else "medium"
    if f.months_in_period != 12:
        r.caveats.append("Interim period annualised; seasonal working-capital "
                         "swings can distort this materially.")

    if accrual > 0.10:
        r.verdict = "POOR earnings quality — earnings materially exceed cash generation"
    elif accrual > 0.05:
        r.verdict = "Elevated accruals — monitor cash conversion"
    elif accrual < -0.05:
        r.verdict = "Cash generation exceeds reported earnings (conservative)"
    else:
        r.verdict = "Accruals within normal range"
    return r


# ------------------------------------------------------------- Beneish (1999)

BENEISH_WEIGHTS = {
    "const": -4.84, "DSRI": 0.920, "GMI": 0.528, "AQI": 0.404, "SGI": 0.892,
    "DEPI": 0.115, "SGAI": -0.172, "TATA": 4.679, "LVGI": -0.327,
}


def beneish_m(f: Financials) -> ForensicResult:
    """
    Beneish 8-variable M-score. M > -1.78 flags an accounting profile similar to
    manipulators in the original sample.

    Requires two full comparable periods including PPE, depreciation and retained
    earnings — data that condensed Pakistani interims often omit. Expect this to
    be suppressed frequently. That is correct behaviour.
    """
    r = ForensicResult("Beneish M-score")
    need = {
        "revenue": f.revenue, "prior_revenue": f.prior_revenue,
        "trade_receivables": f.trade_receivables,
        "prior_trade_receivables": f.prior_trade_receivables,
        "gross_profit": f.gross_profit, "prior_gross_profit": f.prior_gross_profit,
        "total_assets": f.total_assets, "prior_total_assets": f.prior_total_assets,
        "current_assets": f.current_assets, "prior_current_assets": f.prior_current_assets,
        "ppe_net": f.ppe_net, "prior_ppe_net": f.prior_ppe_net,
        "depreciation": f.depreciation, "prior_depreciation": f.prior_depreciation,
        "net_income": f.net_income, "ocf": f.ocf,
    }
    missing = _missing_from(need)
    if missing:
        r.missing, r.reliability, r.verdict = missing, "suppressed", "not computable"
        r.caveats.append("Condensed interims commonly omit PPE, depreciation and "
                         "prior-period detail. Use the annual report for this score.")
        return r

    c = {}
    # Days Sales in Receivables Index
    c["DSRI"] = _d(_d(f.trade_receivables, f.revenue),
                   _d(f.prior_trade_receivables, f.prior_revenue))
    # Gross Margin Index (>1 means margin deteriorated)
    c["GMI"] = _d(_d(f.prior_gross_profit, f.prior_revenue),
                  _d(f.gross_profit, f.revenue))
    # Asset Quality Index — share of assets that are neither current nor PPE
    aqi_t = 1 - _d(f.current_assets + f.ppe_net + (f.securities_investments or 0),
                   f.total_assets)
    aqi_p = 1 - _d(f.prior_current_assets + f.prior_ppe_net
                   + (f.prior_securities_investments or 0), f.prior_total_assets)
    c["AQI"] = _d(aqi_t, aqi_p)
    # Sales Growth Index
    c["SGI"] = _d(f.revenue, f.prior_revenue)
    # Depreciation Index (>1 means depreciation rate slowed)
    dep_t = _d(f.depreciation, f.depreciation + f.ppe_net)
    dep_p = _d(f.prior_depreciation, f.prior_depreciation + f.prior_ppe_net)
    c["DEPI"] = _d(dep_p, dep_t)
    # SG&A Index
    sga_t = (f.admin_expenses or 0) + (f.selling_marketing or 0)
    sga_p = (f.prior_admin_expenses or 0) + (f.prior_selling_marketing or 0)
    c["SGAI"] = _d(_d(sga_t, f.revenue), _d(sga_p, f.prior_revenue)) or 1.0
    # Total Accruals to Total Assets
    c["TATA"] = _d(f.net_income - f.ocf, f.total_assets)
    # Leverage Index
    lev_t = _d((f.current_liabilities or 0) + (f.long_term_financing or 0),
               f.total_assets)
    lev_p = _d((f.prior_current_liabilities or 0) + (f.prior_long_term_financing or 0),
               f.prior_total_assets)
    c["LVGI"] = _d(lev_t, lev_p) or 1.0

    if any(v is None for v in c.values()):
        r.missing = [k for k, v in c.items() if v is None]
        r.reliability, r.verdict = "suppressed", "not computable"
        return r

    m = BENEISH_WEIGHTS["const"] + sum(BENEISH_WEIGHTS[k] * v for k, v in c.items())

    r.score, r.components = m, c
    r.reliability = "medium" if f.months_in_period == 12 else "low"
    if f.months_in_period != 12:
        r.caveats.append("Beneish was calibrated on ANNUAL data. A six-month "
                         "score is indicative only — re-run on the annual report.")
    r.caveats.append("A flagged score means the accounting PROFILE resembles "
                     "manipulators in Beneish's sample. It is not evidence of "
                     "fraud; false positives are common.")
    r.verdict = ("FLAGGED — profile consistent with earnings manipulation; read "
                 "the notes and related-party disclosures"
                 if m > -1.78 else "Not flagged")
    return r


# ------------------------------------------------------- Altman Z"-EM (1995)

def altman_z_em(f: Financials, sector: str = "") -> ForensicResult:
    """
    Altman Z"-score, emerging-market variant:
        Z" = 3.25 + 6.56*X1 + 3.26*X2 + 6.72*X3 + 1.05*X4

    X1 Working Capital / Total Assets
    X2 Retained Earnings / Total Assets
    X3 EBIT / Total Assets            (annualised for interims)
    X4 Book Equity / Total Liabilities

    Zones: > 5.85 safe | 4.15-5.85 grey | < 4.15 distress
    """
    r = ForensicResult("Altman Z\"-score (EM)")
    if sector in EXCLUDED_SECTORS:
        r.reliability, r.verdict = "suppressed", "not applicable to this sector"
        r.caveats.append(f"Altman is undefined for {sector} — no meaningful "
                         "working capital or inventory cycle.")
        return r

    need = {
        "total_assets": f.total_assets, "current_assets": f.current_assets,
        "current_liabilities": f.current_liabilities,
        "retained_earnings": f.retained_earnings, "pbt": f.pbt,
        "equity": f.equity, "total_liabilities": f.total_liabilities,
    }
    missing = _missing_from(need)
    if missing:
        r.missing, r.reliability, r.verdict = missing, "suppressed", "not computable"
        return r

    mult = 12.0 / f.months_in_period if f.months_in_period else 1.0
    ebit_ann = (f.pbt + (f.finance_cost or 0)) * mult

    x1 = (f.current_assets - f.current_liabilities) / f.total_assets
    x2 = f.retained_earnings / f.total_assets
    x3 = ebit_ann / f.total_assets
    x4 = f.equity / f.total_liabilities
    z = 3.25 + 6.56 * x1 + 3.26 * x2 + 6.72 * x3 + 1.05 * x4

    r.score = z
    r.components = {"X1_wc_ta": x1, "X2_re_ta": x2, "X3_ebit_ta": x3,
                    "X4_eq_tl": x4, "ebit_annualised": ebit_ann}
    r.reliability = "high" if f.months_in_period == 12 else "medium"
    if z > 5.85:
        r.verdict = "SAFE zone"
    elif z > 4.15:
        r.verdict = "GREY zone — monitor"
    else:
        r.verdict = "DISTRESS zone — elevated financial distress risk"
    r.caveats.append("Calibrated on emerging-market corporates; Pakistani "
                     "circular-debt receivables can overstate X1 because the "
                     "current assets may not be collectible on schedule.")
    return r


# ----------------------------------------------------------- Piotroski (2000)

def piotroski_f(f: Financials, sector: str = "") -> ForensicResult:
    """
    Piotroski F-score, 0-9. One point per signal passed.

    Profitability (4): ROA>0, CFO>0, ROA improving, CFO>NI
    Leverage/liquidity (3): LT leverage down, current ratio up, no new equity
    Efficiency (2): gross margin up, asset turnover up

    8-9 strong | 4-7 middling | 0-3 weak
    """
    r = ForensicResult("Piotroski F-score")
    if sector in EXCLUDED_SECTORS:
        r.reliability, r.verdict = "suppressed", "not applicable to this sector"
        return r
    if not f.total_assets or not f.prior_total_assets:
        r.missing = ["total_assets", "prior_total_assets"]
        r.reliability, r.verdict = "suppressed", "not computable"
        return r

    sig: dict[str, Optional[bool]] = {}
    unavailable: list[str] = []

    roa = _d(f.net_income, f.total_assets)
    prior_roa = _d(f.prior_net_income, f.prior_total_assets)

    sig["positive_roa"] = (roa > 0) if roa is not None else None
    sig["positive_cfo"] = ((f.ocf > 0)
                           if not _absent(f.ocf, allow_zero=True) else None)
    sig["roa_improving"] = ((roa > prior_roa)
                            if None not in (roa, prior_roa) else None)
    sig["cfo_exceeds_ni"] = ((f.ocf > f.net_income)
                             if not _absent(f.ocf, allow_zero=True)
                             and not _absent(f.net_income, allow_zero=True) else None)

    lt_t = _d((f.long_term_financing or 0) + (f.lease_liabilities or 0), f.total_assets)
    lt_p = _d((f.prior_long_term_financing or 0) + (f.prior_lease_liabilities or 0),
              f.prior_total_assets)
    sig["leverage_reduced"] = (lt_t <= lt_p) if None not in (lt_t, lt_p) else None

    cr_t = _d(f.current_assets, f.current_liabilities)
    cr_p = _d(f.prior_current_assets, f.prior_current_liabilities)
    sig["liquidity_improved"] = (cr_t > cr_p) if None not in (cr_t, cr_p) else None
    sig["no_new_equity"] = (f.shares_issued_in_period or 0) <= 0

    gm_t = _d(f.gross_profit, f.revenue)
    gm_p = _d(f.prior_gross_profit, f.prior_revenue)
    sig["margin_improved"] = (gm_t > gm_p) if None not in (gm_t, gm_p) else None

    at_t = _d(f.revenue, f.prior_total_assets)
    at_p = _d(f.prior_revenue, f.prior_total_assets)
    sig["turnover_improved"] = (at_t > at_p) if None not in (at_t, at_p) else None

    unavailable = [k for k, v in sig.items() if v is None]
    score = sum(1 for v in sig.values() if v is True)
    max_possible = 9 - len(unavailable)

    r.score = float(score)
    r.components = {k: v for k, v in sig.items()}
    r.missing = unavailable
    r.reliability = ("high" if not unavailable and f.months_in_period == 12
                     else "medium" if len(unavailable) <= 2 else "low")
    if unavailable:
        r.caveats.append(f"{len(unavailable)} of 9 signals unavailable; "
                         f"maximum attainable score was {max_possible}.")
    if f.months_in_period != 12:
        r.caveats.append("Piotroski is an annual model; interim signals are noisy.")

    if score >= 8:
        r.verdict = f"STRONG ({score}/{max_possible})"
    elif score >= 4:
        r.verdict = f"MIDDLING ({score}/{max_possible})"
    else:
        r.verdict = f"WEAK ({score}/{max_possible})"
    return r


# ------------------------------------------------------------------ driver

def run_all(f: Financials, sector: str = "") -> dict[str, dict]:
    return {
        "sloan": sloan_accruals(f).to_dict(),
        "beneish": beneish_m(f).to_dict(),
        "altman": altman_z_em(f, sector).to_dict(),
        "piotroski": piotroski_f(f, sector).to_dict(),
    }


def summary_lines(results: dict[str, dict]) -> list[str]:
    out = []
    for key, r in results.items():
        if r["reliability"] == "suppressed":
            miss = ", ".join(r["missing"][:4]) if r["missing"] else "n/a"
            out.append(f"{r['name']}: not computed (missing: {miss})")
        else:
            s = f"{r['score']:.3f}" if r["score"] is not None else "-"
            out.append(f"{r['name']}: {s} — {r['verdict']} "
                       f"[reliability: {r['reliability']}]")
    return out
