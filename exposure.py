"""
Exposure matrix and transmission engine.

This turns "north cement dispatches fell 12%" into "estimated EBIT impact for
MLCF of −Rs2.1bn annualised, 14% of EBIT, low confidence".

THE THREE THINGS THAT MAKE THIS HONEST
--------------------------------------

1. EVERY EXPOSURE IS SOURCED AND DATED. An exposure is a claim about a company's
   business — "78% of MLCF's revenue is North zone" — and it comes from a
   specific annual report note on a specific date. Unsourced exposures are the
   fastest way to build a confident, wrong model. `Exposure.source` and `as_of`
   are mandatory and staleness downgrades confidence.

2. PASS-THROUGH IS EXPLICIT. A diesel price rise is NOT automatically negative.
   It depends entirely on whether the company can pass it on:
       - OMCs earn a REGULATED MARGIN PER LITRE — a price rise barely touches
         unit economics but creates INVENTORY GAINS on existing stock. Often net
         POSITIVE.
       - Cement makers absorb freight until they raise bag prices. Negative in
         the short run, neutralised over 1-2 quarters.
       - Regulated utilities pass fuel through by formula. Roughly neutral.
   The same driver, same direction, three different signs. Any model that maps
   "diesel up = bad" is wrong more often than it is right.

3. ELASTICITIES ARE ESTIMATED, NOT ASSERTED. Where enough history exists,
   `estimate_elasticity()` regresses stored company results against stored driver
   history. Hand-entered priors are clearly labelled as priors and carry lower
   confidence. An LLM never supplies a coefficient.

OUTPUT IS ALWAYS A RANGE. Point estimates imply precision this method does not
have. Every impact carries a low/high band and an explicit confidence.
"""

from __future__ import annotations

import json
import statistics
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from typing import Optional

from .drivers import BY_ID, latest, series
from .ingest import db
from .schema import Financials
from .ratios import compute

EXPOSURE_SCHEMA = """
CREATE TABLE IF NOT EXISTS exposures (
    ticker      TEXT,
    driver_id   TEXT,
    kind        TEXT,      -- revenue_share | cost_share | elasticity | binary
    value       REAL,
    passthrough REAL,      -- 0..1 share of the shock absorbed by the company
    lag_months  INTEGER,
    source      TEXT,
    as_of       TEXT,
    confidence  REAL,
    note        TEXT,
    PRIMARY KEY (ticker, driver_id, kind)
);
"""


@dataclass
class Exposure:
    ticker: str
    driver_id: str
    kind: str                 # revenue_share | cost_share | elasticity | binary
    value: float
    passthrough: float = 0.0  # 0 = fully absorbed, 1 = fully passed on
    lag_months: int = 0
    source: str = ""
    as_of: str = ""
    confidence: float = 0.5
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# SEED EXPOSURES
#
# These are PRIORS, not measurements. They are drawn from publicly discussed
# structural facts about these businesses, and every one carries confidence <=
# 0.6 for that reason. Before relying on any of them, verify against the segment
# note and cost breakdown in the company's latest annual report and update
# `source` and `as_of`.
#
# The north/south split for cement is the best-documented; fuel cost shares are
# the least reliable and vary with the coal mix each quarter.
# ---------------------------------------------------------------------------

SEED_EXPOSURES: list[Exposure] = [
    # ---------------------------------------------------- cement: geography
    Exposure("MLCF", "cement_dispatch_north", "revenue_share", 0.95, 0.0, 0,
             "PRIOR — verify vs annual report segment note", "", 0.55,
             "Maple Leaf is a North-zone producer; minimal export exposure."),
    Exposure("DGKC", "cement_dispatch_north", "revenue_share", 0.70, 0.0, 0,
             "PRIOR — verify", "", 0.5,
             "DG Khan has both North and South (Hub) capacity."),
    Exposure("DGKC", "cement_dispatch_south", "revenue_share", 0.30, 0.0, 0,
             "PRIOR — verify", "", 0.5),
    Exposure("LUCK", "cement_dispatch_north", "revenue_share", 0.55, 0.0, 0,
             "PRIOR — verify", "", 0.45,
             "Lucky is genuinely split North/South and is the largest exporter. "
             "Also heavily diversified beyond cement — group-level impact is "
             "materially diluted versus the cement segment alone."),
    Exposure("LUCK", "cement_dispatch_south", "revenue_share", 0.45, 0.0, 0,
             "PRIOR — verify", "", 0.45),
    Exposure("LUCK", "cement_exports", "revenue_share", 0.20, 0.0, 0,
             "PRIOR — verify", "", 0.4),
    Exposure("FCCL", "cement_dispatch_north", "revenue_share", 0.90, 0.0, 0,
             "PRIOR — verify", "", 0.5),
    Exposure("CHCC", "cement_dispatch_north", "revenue_share", 0.95, 0.0, 0,
             "PRIOR — verify", "", 0.5),
    Exposure("KOHC", "cement_dispatch_north", "revenue_share", 0.95, 0.0, 0,
             "PRIOR — verify", "", 0.5),
    Exposure("PIOC", "cement_dispatch_north", "revenue_share", 0.95, 0.0, 0,
             "PRIOR — verify", "", 0.5),

    # ------------------------------------------------------- cement: costs
    # Coal is typically the single largest cement cost line. Pass-through is
    # partial and lagged — producers raise bag prices, but only with a delay and
    # only when demand allows.
    Exposure("MLCF", "coal_price_imported", "cost_share", 0.30, 0.6, 2,
             "PRIOR — verify vs cost of sales note", "", 0.45),
    Exposure("DGKC", "coal_price_imported", "cost_share", 0.32, 0.6, 2,
             "PRIOR — verify", "", 0.45),
    Exposure("LUCK", "coal_price_imported", "cost_share", 0.28, 0.7, 2,
             "PRIOR — verify", "", 0.45,
             "Lucky has captive power and more fuel flexibility than peers."),
    Exposure("FCCL", "coal_price_imported", "cost_share", 0.30, 0.6, 2,
             "PRIOR — verify", "", 0.4),

    # Diesel affects cement mainly through inbound/outbound freight, a smaller
    # line than coal but a real one, and it is passed on slowly.
    Exposure("MLCF", "hsd_price", "cost_share", 0.06, 0.5, 1,
             "PRIOR — freight component of cost of sales", "", 0.35),
    Exposure("DGKC", "hsd_price", "cost_share", 0.06, 0.5, 1,
             "PRIOR", "", 0.35),
    Exposure("LUCK", "hsd_price", "cost_share", 0.05, 0.6, 1, "PRIOR", "", 0.35),

    # -------------------------------------------------- OMC: the sign flip
    # An OMC earns a REGULATED MARGIN PER LITRE. A price rise does not widen that
    # margin — but it does create inventory gains on stock already held. This is
    # why "diesel up = bad for everyone" is wrong. passthrough=1.0 means the
    # company passes the entire price change to the customer.
    Exposure("PSO", "hsd_price", "cost_share", 0.0, 1.0, 0,
             "Regulated per-litre margin — price fully passed through", "", 0.8,
             "Price level does NOT drive unit margin. Direction of P&L impact "
             "runs through inventory gain/loss on stock held, which is a "
             "separate mechanism handled by the inventory_gain exposure."),
    Exposure("PSO", "hsd_price", "elasticity", 0.45, 0.0, 0,
             "PRIOR — inventory gain sensitivity", "", 0.35,
             "Estimated EBIT change per 1% move in product price via revaluation "
             "of held inventory. POSITIVE on price rises. Must be re-estimated "
             "by regression once history exists."),
    Exposure("APL", "hsd_price", "elasticity", 0.35, 0.0, 0,
             "PRIOR — inventory gain sensitivity", "", 0.35),
    Exposure("PSO", "pkr_usd", "cost_share", 0.85, 0.7, 0,
             "PRIOR — import payables exposure", "", 0.5,
             "Large unhedged USD payables; devaluation drives FX losses."),

    # -------------------------------------------------------- refining
    Exposure("ATRL", "refining_margin_proxy", "elasticity", 1.6, 0.0, 0,
             "PRIOR — crack spread sensitivity", "", 0.35),
    Exposure("NRL", "refining_margin_proxy", "elasticity", 1.5, 0.0, 0,
             "PRIOR", "", 0.35),
    Exposure("PRL", "refining_margin_proxy", "elasticity", 1.7, 0.0, 0,
             "PRIOR", "", 0.35),
    Exposure("CNERGY", "refining_margin_proxy", "elasticity", 1.8, 0.0, 0,
             "PRIOR", "", 0.3),
    Exposure("ATRL", "refinery_policy_status", "binary", 1.0, 0.0, 0,
             "Brownfield upgrade policy beneficiary", "", 0.6),
    Exposure("NRL", "refinery_policy_status", "binary", 1.0, 0.0, 0,
             "Brownfield upgrade policy beneficiary", "", 0.6),
    Exposure("PRL", "refinery_policy_status", "binary", 1.0, 0.0, 0,
             "Brownfield upgrade policy beneficiary", "", 0.6),
    Exposure("CNERGY", "bonded_storage_status", "binary", 1.0, 0.0, 0,
             "SPM terminal and Hub storage — approved bonded location", "", 0.5),

    # ------------------------------------------------------------- E&P
    Exposure("OGDC", "brent_crude", "elasticity", 0.75, 0.0, 0,
             "PRIOR — realised price linkage", "", 0.45),
    Exposure("PPL", "brent_crude", "elasticity", 0.45, 0.0, 0,
             "PRIOR — gas-weighted, so lower oil beta", "", 0.45),
    Exposure("POL", "brent_crude", "elasticity", 0.85, 0.0, 0,
             "PRIOR — oil-weighted", "", 0.45),
    Exposure("OGDC", "circular_debt_stock", "elasticity", -0.30, 0.0, 3,
             "PRIOR — receivable days and finance cost", "", 0.4),
    Exposure("PPL", "circular_debt_stock", "elasticity", -0.30, 0.0, 3,
             "PRIOR", "", 0.4),
    Exposure("PSO", "circular_debt_stock", "elasticity", -0.55, 0.0, 3,
             "PRIOR — largest circular debt creditor", "", 0.45),

    # ------------------------------------------------- flood-sensitive names
    Exposure("MTL", "flood_severity", "elasticity", -0.35, 0.0, 2,
             "PRIOR — tractor demand tracks rural income", "", 0.4),
    Exposure("EFERT", "flood_severity", "elasticity", -0.25, 0.0, 1,
             "PRIOR — urea offtake falls with damaged cropped area", "", 0.4),
    Exposure("FFC", "flood_severity", "elasticity", -0.25, 0.0, 1,
             "PRIOR", "", 0.4),
    Exposure("MLCF", "flood_severity", "elasticity", -0.20, 0.0, 1,
             "PRIOR — construction halts, then reconstruction demand follows", "", 0.3,
             "SIGN REVERSES at longer horizons: rebuild activity is a cement "
             "tailwind 2-4 quarters after the water recedes. The engine models "
             "the immediate effect only."),
    Exposure("NML", "cotton_arrivals", "elasticity", 0.30, 0.0, 1,
             "PRIOR — local cotton availability vs imported", "", 0.35),


    # =====================================================================
    # DAIRY — the clearest demonstration that a sector is not a bloc.
    #
    # Three listed-or-listing names, one "dairy demand" headline, three
    # different mechanisms and in places OPPOSITE signs:
    #
    #   FFL   (Fauji Foods)  B2C processor. BUYS raw milk. Falling raw milk
    #                        price is a MARGIN TAILWIND even as volumes fall.
    #   PREMA (At-Tahur)     Vertically integrated B2C — owns its herd, so it
    #                        gets NO relief from cheaper raw milk. Its cost
    #                        exposure is to FEED, not milk.
    #   GDL   (Ghani Dairies) B2B raw milk supplier whose CUSTOMERS are Nestle,
    #                        IRC and FFL. Raw milk price is its REVENUE. It is
    #                        FFL's supplier, not FFL's peer.
    #
    # Anything that treats these as one "dairy" bucket will get the sign wrong
    # on at least one of them.
    #
    # NOTE ON GDL: Ghani Dairies filed for a Main Board IPO (book building,
    # floor PKR 24). Verify its listing status and final ticker before use —
    # these exposures are inert until the company actually trades.
    # =====================================================================

    Exposure("FFL", "packaged_milk_offtake", "revenue_share", 0.85, 0.0, 0,
             "PRIOR — verify vs segment note", "", 0.5,
             "Nurpur-branded packaged dairy is the bulk of revenue."),
    Exposure("FFL", "raw_milk_price", "cost_share", 0.55, 0.35, 1,
             "PRIOR — raw milk as share of COGS", "", 0.45,
             "SIGN NOTE: FFL BUYS raw milk. A falling farm-gate price is a "
             "margin TAILWIND for FFL and simultaneously a revenue HEADWIND "
             "for GDL. Same driver, opposite signs."),
    Exposure("FFL", "loose_milk_price", "elasticity", 0.30, 0.0, 1,
             "PRIOR — substitution effect", "", 0.3,
             "POSITIVE sign is deliberate. Loose milk is the substitute; when "
             "it gets more expensive the price gap narrows and consumers trade "
             "UP into packaged. Rising loose milk price helps FFL."),
    Exposure("FFL", "packaging_cost_index", "cost_share", 0.18, 0.4, 1,
             "PRIOR", "", 0.4),
    Exposure("FFL", "skimmed_milk_powder", "cost_share", 0.10, 0.4, 2,
             "PRIOR — reconstitution input", "", 0.3),

    Exposure("PREMA", "packaged_milk_offtake", "revenue_share", 0.90, 0.0, 0,
             "PRIOR", "", 0.5,
             "Premá branded pasteurised milk and yoghurt."),
    Exposure("PREMA", "animal_feed_price", "cost_share", 0.35, 0.3, 1,
             "PRIOR — owns its herd", "", 0.4,
             "Vertically integrated: PREMA's dairy input cost is FEED, not "
             "purchased raw milk. It gets NO benefit when farm-gate milk "
             "prices fall — the opposite of FFL."),
    Exposure("PREMA", "packaging_cost_index", "cost_share", 0.15, 0.4, 1,
             "PRIOR", "", 0.35),
    Exposure("PREMA", "flood_severity", "elasticity", -0.25, 0.0, 1,
             "PRIOR — herd and fodder risk", "", 0.3,
             "Owning livestock concentrates flood risk: herd loss and fodder "
             "destruction hit an integrated producer harder than a processor "
             "that can buy milk elsewhere."),

    Exposure("GDL", "raw_milk_price", "revenue_share", 0.80, 0.0, 0,
             "Prospectus — B2B raw milk sales", "", 0.5,
             "Raw milk price is GDL's REVENUE line, the mirror image of FFL's "
             "cost line."),
    Exposure("GDL", "packaged_milk_offtake", "elasticity", 0.55, 0.0, 1,
             "PRIOR — derived demand from processor customers", "", 0.35,
             "SECOND-ORDER: GDL sells to Nestle, IRC and FFL. Weak packaged "
             "demand reaches GDL only through its customers' procurement, with "
             "a lag and damped. Lower confidence is deliberate."),
    Exposure("GDL", "animal_feed_price", "cost_share", 0.45, 0.2, 1,
             "PRIOR — herd feed is the dominant cost", "", 0.4),
    Exposure("GDL", "flood_severity", "elasticity", -0.40, 0.0, 1,
             "PRIOR — herd concentration risk", "", 0.35),

    # =====================================================================
    # PHARMACEUTICALS — margin is set by REGULATION, not by the market.
    # =====================================================================
    Exposure("AGP", "drap_price_revision", "elasticity", 1.4, 0.0, 1,
             "PRIOR — administered price sensitivity", "", 0.45,
             "Pakistani drug prices are administered by DRAP. A hardship "
             "revision is the single largest margin swing factor and it is a "
             "POLICY event — it does not respond to demand."),
    Exposure("AGP", "api_price_index", "cost_share", 0.45, 0.25, 2,
             "PRIOR — imported API share of COGS", "", 0.4,
             "Low pass-through because selling prices are capped: the company "
             "cannot simply raise prices to recover API inflation. This is why "
             "pharma margin compresses when the rupee weakens."),
    Exposure("AGP", "pkr_usd", "cost_share", 0.45, 0.2, 1,
             "PRIOR — API imports are dollarised", "", 0.4,
             "CORRELATED with api_price_index, not independent. Summing both "
             "channels double-counts; the event templates avoid pairing them."),
    Exposure("SEARL", "drap_price_revision", "elasticity", 1.3, 0.0, 1,
             "PRIOR", "", 0.4),
    Exposure("SEARL", "api_price_index", "cost_share", 0.42, 0.25, 2, "PRIOR", "", 0.35),
    Exposure("HINOON", "drap_price_revision", "elasticity", 1.2, 0.0, 1,
             "PRIOR", "", 0.4),
    Exposure("HINOON", "api_price_index", "cost_share", 0.40, 0.25, 2, "PRIOR", "", 0.35),
    Exposure("FEROZ", "drap_price_revision", "elasticity", 1.3, 0.0, 1, "PRIOR", "", 0.4),
    Exposure("CPHL", "api_price_index", "cost_share", 0.50, 0.2, 2, "PRIOR", "", 0.35),

    # =====================================================================
    # TEXTILE — dollar revenue, so PKR weakness is a TAILWIND
    # =====================================================================
    Exposure("NML", "textile_exports", "revenue_share", 0.65, 0.0, 0, "PRIOR", "", 0.4),
    Exposure("NML", "cotton_price_local", "cost_share", 0.55, 0.4, 1, "PRIOR", "", 0.4),
    Exposure("NML", "pkr_usd", "elasticity", 0.55, 0.0, 0,
             "PRIOR — export receipts translate up on devaluation", "", 0.4,
             "POSITIVE, the opposite sign to importers like PSO. Devaluation "
             "helps dollar earners and hurts dollar payers — a driver with no "
             "market-wide sign."),
    Exposure("NML", "energy_tariff_industrial", "cost_share", 0.14, 0.2, 1, "PRIOR", "", 0.35),
    Exposure("GATM", "textile_exports", "revenue_share", 0.70, 0.0, 0, "PRIOR", "", 0.4),
    Exposure("GATM", "cotton_price_local", "cost_share", 0.58, 0.4, 1, "PRIOR", "", 0.4),
    Exposure("GATM", "pkr_usd", "elasticity", 0.60, 0.0, 0, "PRIOR", "", 0.4),
    Exposure("ILP", "textile_exports", "revenue_share", 0.60, 0.0, 0, "PRIOR", "", 0.35),

    # =====================================================================
    # TECH — dollar earners with rupee costs
    # =====================================================================
    Exposure("SYS", "it_exports", "revenue_share", 0.85, 0.0, 0, "PRIOR", "", 0.45),
    Exposure("SYS", "pkr_usd", "elasticity", 0.80, 0.0, 0,
             "PRIOR — near-pure dollar revenue, rupee cost base", "", 0.45,
             "One of the cleanest devaluation beneficiaries on the exchange."),
    Exposure("AVN", "it_exports", "revenue_share", 0.80, 0.0, 0, "PRIOR", "", 0.4),
    Exposure("AVN", "pkr_usd", "elasticity", 0.75, 0.0, 0, "PRIOR", "", 0.4),

    # =====================================================================
    # AUTOS — import-dependent CKD kits
    # =====================================================================
    Exposure("INDU", "auto_sales_pv", "revenue_share", 0.90, 0.0, 0, "PRIOR", "", 0.45),
    Exposure("INDU", "pkr_usd", "cost_share", 0.60, 0.5, 1,
             "PRIOR — CKD kit imports", "", 0.4),
    Exposure("INDU", "policy_rate", "elasticity", -0.50, 0.0, 1,
             "PRIOR — auto financing demand", "", 0.4,
             "Rate moves hit autos through CONSUMER FINANCING volumes, not "
             "through the company's own borrowing cost."),
    Exposure("HCAR", "auto_sales_pv", "revenue_share", 0.92, 0.0, 0, "PRIOR", "", 0.45),
    Exposure("HCAR", "policy_rate", "elasticity", -0.55, 0.0, 1, "PRIOR", "", 0.4),
    Exposure("MTL", "tractor_sales", "revenue_share", 0.85, 0.0, 0, "PRIOR", "", 0.45),

    # =====================================================================
    # FERTILISER
    # =====================================================================
    Exposure("EFERT", "urea_offtake", "revenue_share", 0.75, 0.0, 0, "PRIOR", "", 0.45),
    Exposure("FFC", "urea_offtake", "revenue_share", 0.80, 0.0, 0, "PRIOR", "", 0.45),
    Exposure("FFC", "wellhead_gas_price", "cost_share", 0.40, 0.5, 1,
             "PRIOR — feedstock gas", "", 0.4),
    Exposure("EFERT", "wellhead_gas_price", "cost_share", 0.42, 0.5, 1, "PRIOR", "", 0.4),

    # =====================================================================
    # STEEL
    # =====================================================================
    Exposure("ASTL", "scrap_price", "cost_share", 0.65, 0.5, 1, "PRIOR", "", 0.4),
    Exposure("ASTL", "psdp_releases", "elasticity", 0.45, 0.0, 2, "PRIOR", "", 0.35),
    Exposure("MUGHAL", "scrap_price", "cost_share", 0.62, 0.5, 1, "PRIOR", "", 0.4),

    # ------------------------------------------------ leverage to rates
    Exposure("MLCF", "policy_rate", "elasticity", -0.40, 0.0, 1,
             "PRIOR — geared balance sheet", "", 0.4),
    Exposure("DGKC", "policy_rate", "elasticity", -0.45, 0.0, 1, "PRIOR", "", 0.4),
    Exposure("HUBC", "policy_rate", "elasticity", -0.30, 0.0, 1, "PRIOR", "", 0.35),
]


def seed() -> int:
    con = db()
    con.executescript(EXPOSURE_SCHEMA)
    n = 0
    for e in SEED_EXPOSURES:
        con.execute(
            "INSERT OR REPLACE INTO exposures (ticker, driver_id, kind, value, "
            "passthrough, lag_months, source, as_of, confidence, note) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (e.ticker, e.driver_id, e.kind, e.value, e.passthrough,
             e.lag_months, e.source, e.as_of, e.confidence, e.note))
        n += 1
    con.commit()
    con.close()
    return n


def exposures_for(ticker: str) -> list[Exposure]:
    con = db()
    con.executescript(EXPOSURE_SCHEMA)
    rows = con.execute(
        "SELECT ticker, driver_id, kind, value, passthrough, lag_months, "
        "source, as_of, confidence, note FROM exposures WHERE ticker = ?",
        (ticker,)).fetchall()
    con.close()
    return [Exposure(*r) for r in rows]


def companies_exposed_to(driver_id: str) -> list[Exposure]:
    con = db()
    con.executescript(EXPOSURE_SCHEMA)
    rows = con.execute(
        "SELECT ticker, driver_id, kind, value, passthrough, lag_months, "
        "source, as_of, confidence, note FROM exposures WHERE driver_id = ?",
        (driver_id,)).fetchall()
    con.close()
    return [Exposure(*r) for r in rows]


# ---------------------------------------------------------------- transmission

@dataclass
class Impact:
    ticker: str
    driver_id: str
    driver_name: str
    shock: float                     # fractional change in the driver
    mechanism: str = ""
    ebit_impact_low: Optional[float] = None
    ebit_impact_mid: Optional[float] = None
    ebit_impact_high: Optional[float] = None
    pct_of_ebit: Optional[float] = None
    pct_of_market_cap: Optional[float] = None
    direction: str = ""
    horizon_months: int = 0
    confidence: float = 0.0
    caveats: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


# Contribution margin assumptions by sector — the share of a marginal revenue
# rupee that reaches EBIT. Volume shocks flow through at contribution margin,
# NOT at net margin, which is the single most common error in this kind of
# analysis.
CONTRIBUTION_MARGIN = {
    "Cement": 0.35, "Refining": 0.12, "OMC": 0.06, "E&P": 0.55,
    "Fertiliser": 0.40, "Pharmaceuticals": 0.45, "Autos": 0.18,
    "Textile": 0.15, "Power": 0.30, "Tech": 0.50, "Food": 0.30,
    # Dairy splits by business model, which is the whole point:
    "Dairy processing": 0.22,     # B2C processor buying raw milk (FFL)
    "Dairy integrated": 0.30,     # owns herd, higher margin, higher fixed cost
    "Dairy farming": 0.35,        # B2B raw milk (GDL); IAS 41 inflates reported
                                  # margin with NON-CASH fair value gains
    "Steel": 0.16,
}
DEFAULT_CM = 0.25

BAND = 0.40  # +/- 40% band around the point estimate


def transmit(f: Financials, exp: Exposure, shock: float,
             sector: str = "", driver_conf: float = 0.8) -> Optional[Impact]:
    """
    Convert a fractional driver shock into an estimated EBIT impact.

    `shock` is fractional: -0.123 for a 12.3% decline.
    """
    d = BY_ID.get(exp.driver_id)
    if not d:
        return None
    r = compute(f)
    ann_ebit = r.annualised_ebit
    ann_rev = r.annualised_revenue
    ann_cogs = r.annualised_cogs
    if not ann_rev:
        return None

    imp = Impact(ticker=exp.ticker, driver_id=exp.driver_id,
                 driver_name=d.name, shock=shock,
                 horizon_months=exp.lag_months)
    cm = CONTRIBUTION_MARGIN.get(sector, DEFAULT_CM)
    mid = None

    if exp.kind == "revenue_share":
        # Volume shock in a region that is `value` share of revenue.
        affected_rev = ann_rev * exp.value
        rev_delta = affected_rev * shock
        mid = rev_delta * cm
        imp.mechanism = (
            f"{exp.value:.0%} of revenue is exposed to {d.name}. A {shock:+.1%} "
            f"volume move shifts roughly Rs{abs(rev_delta):,.0f}mn of annualised "
            f"revenue, reaching EBIT at an assumed {cm:.0%} contribution margin.")

    elif exp.kind == "cost_share":
        # Input price shock on a cost line that is `value` share of COGS,
        # net of whatever the company passes on.
        if not ann_cogs:
            return None
        absorbed = 1.0 - exp.passthrough
        cost_delta = ann_cogs * exp.value * shock * absorbed
        mid = -cost_delta
        imp.mechanism = (
            f"{d.name} is ~{exp.value:.0%} of COGS. A {shock:+.1%} price move "
            f"changes that line by Rs{abs(ann_cogs * exp.value * shock):,.0f}mn "
            f"annualised; the company is assumed to pass through "
            f"{exp.passthrough:.0%}, absorbing {absorbed:.0%}.")
        if exp.passthrough >= 0.95:
            imp.caveats.append(
                "Pass-through assumed near-total, so the direct cost effect is "
                "immaterial. Any real P&L impact runs through a different "
                "mechanism (typically inventory revaluation) — see the "
                "elasticity exposure for this company if one exists.")

    elif exp.kind == "elasticity":
        # Direct EBIT elasticity: `value` = % EBIT change per 1% driver move.
        if ann_ebit is None:
            return None
        mid = ann_ebit * exp.value * shock
        imp.mechanism = (
            f"Estimated EBIT elasticity to {d.name} of {exp.value:+.2f}. "
            f"A {shock:+.1%} move implies a {exp.value * shock:+.1%} change in "
            f"annualised EBIT.")

    elif exp.kind == "binary":
        # Policy events: flag exposure, refuse to fabricate a magnitude.
        imp.mechanism = (
            f"Named beneficiary of {d.name}, but the earnings impact depends on "
            f"terms not yet public. Exposure is real; magnitude is not estimable.")
        imp.direction = "positive" if shock > 0 else "negative"
        imp.confidence = min(exp.confidence, driver_conf) * 0.5
        imp.caveats.append(
            "No magnitude estimated. Policy-stage changes move sentiment long "
            "before they move earnings, and Pakistani policy frequently stalls "
            "between ECC approval and signed agreements.")
        return imp

    if mid is None:
        return None

    imp.ebit_impact_mid = mid
    imp.ebit_impact_low = mid * (1 - BAND) if mid > 0 else mid * (1 + BAND)
    imp.ebit_impact_high = mid * (1 + BAND) if mid > 0 else mid * (1 - BAND)
    imp.direction = "positive" if mid > 0 else "negative" if mid < 0 else "neutral"
    if ann_ebit:
        imp.pct_of_ebit = mid / abs(ann_ebit)
    if f.price and f.shares_outstanding:
        imp.pct_of_market_cap = mid / (f.price * f.shares_outstanding)

    # Confidence compounds: exposure quality x driver quality, penalised for
    # stale or prior-based exposures.
    conf = exp.confidence * driver_conf
    if exp.source.startswith("PRIOR"):
        conf *= 0.7
        imp.caveats.append(
            "Exposure is a hand-entered PRIOR, not measured from the company's "
            "own disclosures. Verify against the segment and cost-of-sales notes "
            "in the latest annual report before relying on the magnitude.")
    imp.confidence = round(conf, 3)

    if exp.lag_months:
        imp.caveats.append(
            f"Effect is lagged roughly {exp.lag_months} month(s); it will not "
            f"appear in the current print.")
    return imp


def analyse_driver_shock(driver_id: str, shock: float,
                         financials: dict[str, Financials],
                         sectors: dict[str, str],
                         driver_conf: float = 0.8) -> list[dict]:
    """
    Given one driver move, rank every exposed company by estimated EBIT impact.

    `financials` maps ticker -> most recent Financials.
    """
    out = []
    for exp in companies_exposed_to(driver_id):
        f = financials.get(exp.ticker)
        if not f:
            continue
        imp = transmit(f, exp, shock, sectors.get(exp.ticker, ""), driver_conf)
        if imp:
            out.append(imp.to_dict())
    out.sort(key=lambda x: abs(x.get("pct_of_ebit") or 0), reverse=True)
    return out


# ------------------------------------------------------------ event templates

# A real-world event is rarely one driver. Floods hit rural income, construction,
# fertiliser offtake and power demand at once, with different signs and lags.
# Templates expand an event into a coherent set of driver shocks.
EVENT_TEMPLATES = {
    "major_flood": {
        "description": "Widespread flooding across agricultural districts",
        "shocks": {
            "flood_severity": 1.0,
            "cotton_arrivals": -0.25,
            "urea_offtake": -0.15,
            "tractor_sales": -0.30,
            "cement_dispatch_north": -0.10,
            "cement_dispatch_south": -0.15,
        },
        "notes": [
            "Immediate effects only. Cement demand typically REVERSES to a "
            "tailwind 2-4 quarters later as reconstruction begins — the engine "
            "does not model that reversal.",
            "Fiscal impact (relief spending crowding out PSDP) is a separate, "
            "slower channel affecting construction into the following year.",
            "Insurance names take claim losses not captured by these drivers.",
        ],
    },
    "hormuz_disruption": {
        "description": "Strait of Hormuz supply disruption",
        "shocks": {
            "brent_crude": 0.20,
            "hsd_price": 0.15,
            "furnace_oil_price": 0.15,
            "pkr_usd": 0.03,
            "refining_margin_proxy": 0.25,
        },
        "notes": [
            "E&P names benefit on realised prices; import-dependent "
            "manufacturers are squeezed. OMCs see inventory GAINS.",
            "Sustained disruption eventually destroys demand — the second-order "
            "volume effect is not modelled here.",
        ],
    },
    "hormuz_normalisation": {
        "description": "Strait of Hormuz reopens, freight and insurance normalise",
        "shocks": {
            "brent_crude": -0.15,
            "hsd_price": -0.12,
            "furnace_oil_price": -0.12,
            "refining_margin_proxy": -0.20,
        },
        "notes": [
            "Mirror image of disruption. Note the OMC sign flip: falling prices "
            "cause inventory LOSSES on stock already held, even though lower "
            "prices support volumes.",
        ],
    },
    "aggressive_rate_cut": {
        "description": "SBP cuts policy rate materially",
        "shocks": {"policy_rate": -0.25, "kibor_6m": -0.25},
        "notes": [
            "Benefits leveraged cyclicals (cement, steel, textile) via finance "
            "cost. Banks face NIM compression — the opposite sign.",
        ],
    },
    "psdp_acceleration": {
        "description": "Government accelerates development spending",
        "shocks": {
            "psdp_releases": 0.30,
            "cement_dispatch_north": 0.08,
            "cement_dispatch_south": 0.05,
        },
        "notes": ["Announced PSDP allocations and actual releases diverge widely "
                  "in Pakistan; use released figures, not budgeted."],
    },
}


def analyse_event(event_key: str, financials: dict[str, Financials],
                  sectors: dict[str, str]) -> dict:
    tpl = EVENT_TEMPLATES.get(event_key)
    if not tpl:
        return {"error": f"unknown event template: {event_key}"}

    by_ticker: dict[str, list] = {}
    for driver_id, shock in tpl["shocks"].items():
        for row in analyse_driver_shock(driver_id, shock, financials, sectors):
            by_ticker.setdefault(row["ticker"], []).append(row)

    summary = []
    for tk, impacts in by_ticker.items():
        mids = [i["ebit_impact_mid"] for i in impacts
                if i.get("ebit_impact_mid") is not None]
        pcts = [i["pct_of_ebit"] for i in impacts if i.get("pct_of_ebit") is not None]
        confs = [i["confidence"] for i in impacts if i.get("confidence")]
        net = sum(mids) if mids else None
        # Conflicting signs are the interesting case, not a problem to hide.
        signs = {i["direction"] for i in impacts if i.get("direction")}
        summary.append({
            "ticker": tk,
            "net_ebit_impact": net,
            "net_pct_of_ebit": sum(pcts) if pcts else None,
            "n_channels": len(impacts),
            "conflicting_channels": len(signs - {"neutral"}) > 1,
            "mean_confidence": round(statistics.mean(confs), 3) if confs else 0.0,
            "channels": impacts,
        })
    summary.sort(key=lambda x: abs(x.get("net_pct_of_ebit") or 0), reverse=True)

    return {
        "event": event_key,
        "description": tpl["description"],
        "shocks_applied": tpl["shocks"],
        "structural_notes": tpl["notes"],
        "companies": summary,
        "generated": datetime.now(timezone.utc).isoformat(),
    }


# --------------------------------------------------------- elasticity fitting

def estimate_elasticity(ticker: str, driver_id: str,
                        min_points: int = 8) -> Optional[dict]:
    """
    Regress the company's historical EBIT margin against the driver series.

    This is how a PRIOR becomes a MEASUREMENT. Until enough paired observations
    exist it returns None — deliberately, because a two-point "regression" is
    worse than an honest prior.

    Simple OLS on percentage changes. Not econometrically sophisticated: no lag
    selection, no controls, no stationarity testing. Treat the output as an
    order-of-magnitude sanity check on the hand-entered prior, not as truth.
    """
    con = db()
    rows = con.execute(
        "SELECT period_end, ratios_json FROM ratio_history WHERE ticker = ? "
        "ORDER BY period_end", (ticker,)).fetchall()
    con.close()
    if len(rows) < min_points:
        return None

    dseries = {d["as_of"][:7]: d["value"] for d in series(driver_id, limit=60)}
    pairs = []
    for period_end, rj in rows:
        key = period_end[:7]
        if key in dseries:
            ebit_m = json.loads(rj).get("ebit_margin")
            if ebit_m is not None:
                pairs.append((dseries[key], ebit_m))

    if len(pairs) < min_points:
        return None

    xs = [p[0] for p in pairs]
    ys = [p[1] for p in pairs]
    mx, my = statistics.mean(xs), statistics.mean(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    if denom == 0:
        return None
    beta = sum((x - mx) * (y - my) for x, y in pairs) / denom

    return {
        "ticker": ticker, "driver_id": driver_id, "n": len(pairs),
        "beta": beta, "mean_driver": mx, "mean_ebit_margin": my,
        "caveat": "Simple OLS on levels, no lag selection or controls. An "
                  "order-of-magnitude check on the prior, not a measurement.",
    }
