"""
Driver registry.

A DRIVER is a quantified external variable that moves company economics:
regional cement dispatches, diesel price, coal price, PKR/USD, KIBOR, flood
extent, policy status.

The critical discipline here is that a driver is a NUMBER WITH A SOURCE AND A
DATE, never a sentiment. "Cement demand is weak" is not a driver. "North zone
local dispatches, July 2026, 2.41mn tons, −12.3% YoY, source APCMA monthly" is.

Everything downstream depends on that distinction. An exposure model fed
adjectives produces adjectives; fed numbers it produces estimated rupees.

DATA SOURCES — none of these have clean APIs, all need scraping or manual entry:

  APCMA          monthly cement dispatches, north/south/export split
  OGRA           fortnightly POL prices, monthly product sales by OMC
  PBS            CPI, SPI, LSM index, trade figures
  NEPRA          power tariff determinations, generation mix
  SBP            policy rate, KIBOR, FX reserves, exchange rate
  NFDC           fertiliser offtake by product
  PAMA           auto sales by segment
  NDMA / PDMA    flood extent, districts affected, crop damage
  Petroleum Div  policy status (refinery policy, deregulation, bonded storage)
  PSX / company  segment revenue splits from annual report notes

The exposure engine degrades gracefully when a driver is stale or missing — it
suppresses the estimate rather than extrapolating from an old reading.
"""

from __future__ import annotations

from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone, timedelta
from typing import Optional

from .ingest import db

DRIVER_SCHEMA = """
CREATE TABLE IF NOT EXISTS drivers (
    driver_id   TEXT,
    as_of       TEXT,          -- ISO date the observation refers to
    value       REAL,
    unit        TEXT,
    yoy_change  REAL,          -- fractional, e.g. -0.123
    mom_change  REAL,
    source      TEXT,
    source_url  TEXT,
    confidence  REAL DEFAULT 0.8,
    ingested_at TEXT,
    PRIMARY KEY (driver_id, as_of)
);
CREATE INDEX IF NOT EXISTS idx_drv ON drivers(driver_id, as_of DESC);
"""


@dataclass
class DriverDef:
    driver_id: str
    name: str
    unit: str
    cadence: str            # daily | fortnightly | monthly | quarterly | event
    source: str
    kind: str               # price | volume | rate | event | policy
    stale_after_days: int   # beyond this, an observation is not usable
    notes: str = ""


REGISTRY: list[DriverDef] = [
    # ------------------------------------------------------------- cement
    DriverDef("cement_dispatch_north", "Cement local dispatches — North zone",
              "mn tons", "monthly", "APCMA", "volume", 60,
              "North = Punjab, KP, AJK, Islamabad. ~75-80% of national local "
              "volume. Driven by construction activity and PSDP releases."),
    DriverDef("cement_dispatch_south", "Cement local dispatches — South zone",
              "mn tons", "monthly", "APCMA", "volume", 60,
              "South = Sindh, Balochistan. Smaller local market but the export "
              "gateway via Karachi ports."),
    DriverDef("cement_exports", "Cement exports",
              "mn tons", "monthly", "APCMA", "volume", 60,
              "Overwhelmingly a South-zone phenomenon due to port access."),
    DriverDef("cement_retail_price_north", "Cement retail price — North",
              "PKR/bag", "monthly", "PBS SPI", "price", 45),
    DriverDef("cement_retail_price_south", "Cement retail price — South",
              "PKR/bag", "monthly", "PBS SPI", "price", 45),

    # -------------------------------------------------------------- energy
    DriverDef("hsd_price", "High-speed diesel ex-depot price",
              "PKR/litre", "fortnightly", "OGRA", "price", 20,
              "Revised on the 1st and 16th. Freight cost input for nearly every "
              "goods-producing company; revenue driver for OMCs."),
    DriverDef("mogas_price", "Motor spirit (petrol) price",
              "PKR/litre", "fortnightly", "OGRA", "price", 20),
    DriverDef("furnace_oil_price", "Furnace oil price",
              "PKR/ton", "monthly", "OGRA", "price", 45),
    DriverDef("coal_price_imported", "Imported coal (South Africa RB1, CFR)",
              "USD/ton", "monthly", "Argus/McCloskey", "price", 45,
              "Dominant cement fuel cost. Afghan coal is the local substitute "
              "and its price often diverges."),
    DriverDef("coal_price_afghan", "Afghan coal delivered",
              "PKR/ton", "monthly", "trade press", "price", 45),
    DriverDef("brent_crude", "Brent crude",
              "USD/bbl", "daily", "ICE", "price", 7),
    DriverDef("arab_light", "Arab Light OSP",
              "USD/bbl", "monthly", "Saudi Aramco", "price", 45),
    DriverDef("refining_margin_proxy", "Gasoil crack spread (Singapore)",
              "USD/bbl", "daily", "Platts", "price", 10),
    DriverDef("rlng_price", "RLNG delivered price",
              "USD/mmbtu", "monthly", "OGRA", "price", 45),

    # --------------------------------------------------------------- macro
    DriverDef("policy_rate", "SBP policy rate",
              "%", "event", "SBP", "rate", 90,
              "Directly sets short-term borrowing cost. Highly leveraged names "
              "(cement, textile, steel) are most exposed."),
    DriverDef("kibor_6m", "6-month KIBOR",
              "%", "daily", "SBP", "rate", 10),
    DriverDef("pkr_usd", "PKR/USD interbank",
              "PKR", "daily", "SBP", "rate", 7,
              "Import-dependent COGS and unhedged FX payables. PSO and refiners "
              "carry large FX translation exposure."),
    DriverDef("cpi_yoy", "CPI inflation",
              "%", "monthly", "PBS", "rate", 45),
    DriverDef("lsm_index", "Large-Scale Manufacturing index",
              "index", "monthly", "PBS", "volume", 75),
    DriverDef("psdp_releases", "PSDP development spending released",
              "PKR bn", "quarterly", "Ministry of Planning", "volume", 120,
              "Leading indicator for cement and steel demand."),

    # ------------------------------------------------------------ upstream
    DriverDef("wellhead_gas_price", "Average wellhead gas price",
              "USD/mmbtu", "quarterly", "OGRA", "price", 120),
    DriverDef("circular_debt_stock", "Power sector circular debt",
              "PKR bn", "quarterly", "Power Division", "volume", 120,
              "Determines receivable days for OGDC, PPL, PSO, IPPs."),

    # --------------------------------------------------- fertiliser / agri
    DriverDef("urea_offtake", "Urea offtake",
              "mn tons", "monthly", "NFDC", "volume", 60),
    DriverDef("dap_offtake", "DAP offtake",
              "mn tons", "monthly", "NFDC", "volume", 60),
    DriverDef("cotton_arrivals", "Cotton arrivals",
              "mn bales", "monthly", "PCGA", "volume", 45),

    # ---------------------------------------------------------------- auto
    DriverDef("auto_sales_pv", "Passenger vehicle sales",
              "units", "monthly", "PAMA", "volume", 45),
    DriverDef("tractor_sales", "Tractor sales",
              "units", "monthly", "PAMA", "volume", 45,
              "Rural income proxy; collapses after flooding."),

    # -------------------------------------------------------------- events
    DriverDef("flood_severity", "Flood severity index",
              "0-5 scale", "event", "NDMA", "event", 180,
              "Composite: districts affected, cropped area damaged, population "
              "displaced. 0 = none, 5 = 2022-scale catastrophe."),
    DriverDef("flood_districts_affected", "Districts under flood emergency",
              "count", "event", "NDMA", "event", 120),
    DriverDef("crop_damage_area", "Cropped area damaged",
              "mn acres", "event", "NDMA/provincial", "event", 180),


    # ------------------------------------------------------- dairy / FMCG
    DriverDef("raw_milk_price", "Farm-gate raw milk price",
              "PKR/litre", "monthly", "PBS SPI / trade", "price", 45,
              "COST for processors (FFL, Nestle), REVENUE for B2B dairy farms. "
              "The same driver has OPPOSITE signs across this sector — see the "
              "exposure notes. Vertically integrated players are hedged."),
    DriverDef("packaged_milk_offtake", "Packaged milk volume offtake",
              "mn litres", "quarterly", "company reports / Nielsen", "volume", 120,
              "Branded UHT/pasteurised volumes. Highly price-elastic in Pakistan "
              "because loose milk is a cheap substitute — a packaged price rise "
              "pushes consumers DOWN to loose milk rather than to a rival brand."),
    DriverDef("loose_milk_price", "Loose (unpackaged) milk price",
              "PKR/litre", "monthly", "PBS SPI", "price", 45,
              "The substitute good. Packaged demand improves when the loose "
              "price gap NARROWS, so a rising loose price is a TAILWIND for "
              "packaged processors."),
    DriverDef("skimmed_milk_powder", "Imported skimmed milk powder",
              "USD/ton", "monthly", "GDT / trade", "price", 45),
    DriverDef("animal_feed_price", "Animal feed / fodder price index",
              "index", "monthly", "PBS", "price", 45,
              "Direct COGS for dairy farms holding their own herd."),
    DriverDef("packaging_cost_index", "Packaging material cost (paper/resin)",
              "index", "monthly", "PBS/trade", "price", 60,
              "Tetra and PET packaging — a large, dollarised cost line for "
              "packaged food and dairy processors."),

    # ---------------------------------------------------- pharmaceuticals
    DriverDef("drap_price_revision", "DRAP price revision allowed",
              "% change", "event", "DRAP", "policy", 365,
              "Pakistani drug prices are administered. A hardship-category "
              "revision is the single largest swing factor for pharma margins, "
              "and it is a POLICY event, not a market one."),
    DriverDef("api_price_index", "Active pharmaceutical ingredient price index",
              "index", "monthly", "trade/import data", "price", 60,
              "Almost entirely imported, so this is dollarised — API cost and "
              "PKR weakness are correlated shocks, not independent ones."),
    DriverDef("pharma_market_growth", "IQVIA pharma market growth",
              "% YoY", "quarterly", "IQVIA", "volume", 120),

    # -------------------------------------------------------------- steel
    DriverDef("scrap_price", "Imported steel scrap",
              "USD/ton", "monthly", "trade press", "price", 45),
    DriverDef("rebar_price_local", "Local rebar price",
              "PKR/ton", "monthly", "PBS SPI", "price", 45),

    # ------------------------------------------------------------ textile
    DriverDef("cotton_price_local", "Local cotton (spot)",
              "PKR/maund", "monthly", "PCGA/KCA", "price", 45),
    DriverDef("textile_exports", "Textile export receipts",
              "USD mn", "monthly", "PBS/SBP", "volume", 45),
    DriverDef("energy_tariff_industrial", "Industrial power tariff",
              "PKR/kWh", "event", "NEPRA", "price", 120),

    # --------------------------------------------------------------- tech
    DriverDef("it_exports", "IT and IT-enabled services exports",
              "USD mn", "monthly", "SBP/PSEB", "volume", 45,
              "Dollar revenue with rupee costs — PKR weakness is a TAILWIND "
              "for this sector, the opposite sign to importers."),

    # -------------------------------------------------------------- policy
    DriverDef("refinery_policy_status", "Brownfield Refinery Policy status",
              "0-4 stage", "event", "Petroleum Division", "policy", 365,
              "0 = announced, 1 = draft circulated, 2 = ECC approved, "
              "3 = cabinet ratified, 4 = agreements signed / capex committed. "
              "Stock reactions cluster at 2 and 4; the gap between them is "
              "where Pakistani policy most often stalls."),
    DriverDef("opd_deregulation_status", "Petroleum price deregulation status",
              "0-4 stage", "event", "Petroleum Division", "policy", 365),
    DriverDef("bonded_storage_status", "Bonded storage policy status",
              "0-4 stage", "event", "Petroleum Division", "policy", 365),
    DriverDef("gas_tariff_revision", "Gas tariff revision",
              "% change", "event", "OGRA", "policy", 180),
    DriverDef("imf_review_status", "IMF review status",
              "0-3 stage", "event", "IMF", "policy", 180,
              "0 = pending, 1 = staff-level agreement, 2 = board approval, "
              "3 = disbursed. Drives market-wide risk appetite."),
]

BY_ID = {d.driver_id: d for d in REGISTRY}


@dataclass
class Observation:
    driver_id: str
    as_of: str
    value: float
    unit: str = ""
    yoy_change: Optional[float] = None
    mom_change: Optional[float] = None
    source: str = ""
    source_url: str = ""
    confidence: float = 0.8

    def to_dict(self) -> dict:
        return asdict(self)


def record(obs: Observation) -> None:
    con = db()
    con.executescript(DRIVER_SCHEMA)
    con.execute(
        "INSERT OR REPLACE INTO drivers (driver_id, as_of, value, unit, "
        "yoy_change, mom_change, source, source_url, confidence, ingested_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (obs.driver_id, obs.as_of, obs.value, obs.unit, obs.yoy_change,
         obs.mom_change, obs.source, obs.source_url, obs.confidence,
         datetime.now(timezone.utc).isoformat()))
    con.commit()
    con.close()


def latest(driver_id: str, as_of: Optional[str] = None) -> Optional[dict]:
    """
    Most recent observation at or before `as_of`, with staleness enforced.

    Returns None if the newest reading is older than the driver's
    `stale_after_days`. Suppressing is deliberate: estimating July's cement
    impact from January's dispatch figure is worse than saying nothing.
    """
    d = BY_ID.get(driver_id)
    if not d:
        return None
    con = db()
    con.executescript(DRIVER_SCHEMA)
    if as_of:
        row = con.execute(
            "SELECT driver_id, as_of, value, unit, yoy_change, mom_change, "
            "source, source_url, confidence FROM drivers WHERE driver_id = ? "
            "AND as_of <= ? ORDER BY as_of DESC LIMIT 1",
            (driver_id, as_of)).fetchone()
    else:
        row = con.execute(
            "SELECT driver_id, as_of, value, unit, yoy_change, mom_change, "
            "source, source_url, confidence FROM drivers WHERE driver_id = ? "
            "ORDER BY as_of DESC LIMIT 1", (driver_id,)).fetchone()
    con.close()
    if not row:
        return None

    keys = ["driver_id", "as_of", "value", "unit", "yoy_change", "mom_change",
            "source", "source_url", "confidence"]
    obs = dict(zip(keys, row))

    ref = datetime.fromisoformat(as_of) if as_of else datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    obs_date = datetime.fromisoformat(obs["as_of"])
    if obs_date.tzinfo is None:
        obs_date = obs_date.replace(tzinfo=timezone.utc)
    age_days = (ref - obs_date).days
    obs["age_days"] = age_days
    obs["stale"] = age_days > d.stale_after_days
    if obs["stale"]:
        return None
    return obs


def series(driver_id: str, limit: int = 36) -> list[dict]:
    con = db()
    con.executescript(DRIVER_SCHEMA)
    rows = con.execute(
        "SELECT as_of, value, yoy_change FROM drivers WHERE driver_id = ? "
        "ORDER BY as_of DESC LIMIT ?", (driver_id, limit)).fetchall()
    con.close()
    return [{"as_of": a, "value": v, "yoy_change": y} for a, v, y in rows]
