"""
Cross-sector and business-model tests.

The thesis under test: A SECTOR IS NOT A BLOC. Two companies with the same SIC
code can respond to the same driver in opposite directions because they sit at
different points in the value chain.

The dairy case is the sharpest illustration available on the PSX:

    FFL   B2C processor      BUYS raw milk    -> falling milk price HELPS margin
    PREMA integrated B2C     OWNS its herd    -> no benefit; exposed to FEED
    GDL   B2B raw milk farm  SELLS raw milk   -> falling milk price HURTS revenue

GDL is FFL's SUPPLIER, not FFL's peer. Any system that buckets them together
will get the sign wrong on at least one.

The same structure recurs everywhere:
    PKR devaluation   -> hurts PSO/INDU (dollar payers), helps SYS/NML (earners)
    Diesel price rise -> hurts cement (absorbs), helps PSO (inventory gains)

Run:  python -m psxwatch.test_sectors
"""

import os

from .schema import Financials
from .exposure import (seed, analyse_driver_shock, companies_exposed_to,
                       CONTRIBUTION_MARGIN)
from .bridge import validate_observation, PLAUSIBLE

_results = []


def check(cond, label):
    _results.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    return cond


def mk(tk, rev, cogs, pbt, fin, price, sh):
    return Financials(
        ticker=tk, months_in_period=6, revenue=rev, cogs=cogs,
        gross_profit=rev - cogs, pbt=pbt, finance_cost=fin,
        net_income=pbt * 0.7, total_assets=rev * 2, prior_total_assets=rev * 1.9,
        equity=rev, prior_equity=rev * 0.95, price=price,
        shares_outstanding=sh, prior_revenue=rev * 0.95)


FINS = {
    "FFL":   mk("FFL", 12000, 9600, 700, 400, 14, 1288),
    "PREMA": mk("PREMA", 3200, 2200, 750, 90, 42, 207),
    "GDL":   mk("GDL", 2800, 1900, 620, 120, 24, 429),
    "AGP":   mk("AGP", 9134, 4866, 1360, 319, 173, 280),
    "SEARL": mk("SEARL", 22000, 12000, 2400, 900, 78, 640),
    "PSO":   mk("PSO", 1800000, 1720000, 18000, 9000, 380, 469),
    "SYS":   mk("SYS", 28000, 17000, 9500, 100, 340, 292),
    "NML":   mk("NML", 65000, 55000, 4200, 3800, 68, 351),
    "INDU":  mk("INDU", 95000, 82000, 9000, 300, 1650, 78),
    "MLCF":  mk("MLCF", 40000, 30000, 6000, 1500, 55, 1056),
}
SECT = {"FFL": "Dairy processing", "PREMA": "Dairy integrated",
        "GDL": "Dairy farming", "AGP": "Pharmaceuticals",
        "SEARL": "Pharmaceuticals", "PSO": "OMC", "SYS": "Tech",
        "NML": "Textile", "INDU": "Autos", "MLCF": "Cement"}


def test_dairy_value_chain_signs():
    print("\nDAIRY — raw milk price FALLS 15%: opposite signs within one sector")
    res = analyse_driver_shock("raw_milk_price", -0.15, FINS, SECT)
    by = {r["ticker"]: r for r in res}

    check("FFL" in by and "GDL" in by, "both processor and farm are exposed")
    check(by["FFL"]["ebit_impact_mid"] > 0,
          f"FFL POSITIVE ({by['FFL']['ebit_impact_mid']:+,.0f}mn) — buys milk, "
          "cheaper input")
    check(by["GDL"]["ebit_impact_mid"] < 0,
          f"GDL NEGATIVE ({by['GDL']['ebit_impact_mid']:+,.0f}mn) — sells milk, "
          "lower revenue")
    check((by["FFL"]["ebit_impact_mid"] > 0) != (by["GDL"]["ebit_impact_mid"] > 0),
          "SIGNS DIVERGE within the same 'dairy sector' — the core claim")
    check("PREMA" not in by,
          "PREMA correctly UNAFFECTED — owns its herd, buys no raw milk")


def test_dairy_demand_shock_all_three():
    print("\nDAIRY — packaged offtake FALLS 12%: all three hit, different routes")
    res = analyse_driver_shock("packaged_milk_offtake", -0.12, FINS, SECT)
    by = {r["ticker"]: r for r in res}
    check(len(by) == 3, f"all three dairy names affected: {sorted(by)}")
    check(all(r["ebit_impact_mid"] < 0 for r in by.values()),
          "all negative on a demand decline")
    check(by["GDL"]["horizon_months"] > 0,
          "GDL's hit is LAGGED — it reaches them via customers' procurement")
    check(by["GDL"]["confidence"] < by["FFL"]["confidence"],
          "GDL carries LOWER confidence — second-order derived demand "
          f"({by['GDL']['confidence']} vs {by['FFL']['confidence']})")
    for t in ("FFL", "PREMA", "GDL"):
        print(f"    {t:6} {by[t]['pct_of_ebit']:+7.1%} of EBIT  "
              f"lag={by[t]['horizon_months']}m  conf={by[t]['confidence']}")


def test_loose_milk_substitution_positive():
    print("\nDAIRY — loose milk price RISES 20%: substitution helps packaged")
    res = analyse_driver_shock("loose_milk_price", 0.20, FINS, SECT)
    ffl = next((r for r in res if r["ticker"] == "FFL"), None)
    check(ffl is not None, "FFL exposed to the substitute good")
    check(ffl["ebit_impact_mid"] > 0,
          "POSITIVE — a dearer substitute narrows the gap and trades consumers "
          "UP into packaged milk")


def test_pkr_has_no_market_wide_sign():
    print("\nPKR DEVALUATION 10% — dollar earners vs dollar payers")
    res = analyse_driver_shock("pkr_usd", 0.10, FINS, SECT)
    by = {}
    for r in res:
        if r["ebit_impact_mid"] is not None:
            by.setdefault(r["ticker"], []).append(r["ebit_impact_mid"])
    net = {t: sum(v) for t, v in by.items()}

    check(net.get("SYS", 0) > 0, f"SYS POSITIVE ({net.get('SYS', 0):+,.0f}mn) — "
                                 "dollar revenue, rupee costs")
    check(net.get("NML", 0) > 0, f"NML POSITIVE ({net.get('NML', 0):+,.0f}mn) — "
                                 "textile exporter")
    check(net.get("PSO", 0) < 0, f"PSO NEGATIVE ({net.get('PSO', 0):+,.0f}mn) — "
                                 "unhedged USD import payables")
    check(net.get("INDU", 0) < 0, f"INDU NEGATIVE ({net.get('INDU', 0):+,.0f}mn) "
                                  "— imported CKD kits")
    check(any(v > 0 for v in net.values()) and any(v < 0 for v in net.values()),
          "a single macro driver produces BOTH signs — no market-wide direction")


def test_pharma_regulated_price():
    print("\nPHARMA — margin is set by regulation, not demand")
    res = analyse_driver_shock("drap_price_revision", 0.10, FINS, SECT)
    by = {r["ticker"]: r for r in res}
    check("AGP" in by and "SEARL" in by, "pharma names exposed to DRAP revision")
    check(all(r["ebit_impact_mid"] > 0 for r in by.values()),
          "price revision POSITIVE for all pharma")

    api = analyse_driver_shock("api_price_index", 0.15, FINS, SECT)
    agp_api = next(r for r in api if r["ticker"] == "AGP")
    check(agp_api["ebit_impact_mid"] < 0, "API cost inflation NEGATIVE")
    check(agp_api["mechanism"].find("25%") >= 0 or "pass" in agp_api["mechanism"],
          "mechanism states the limited pass-through")
    print(f"    AGP: DRAP +10% -> {by['AGP']['pct_of_ebit']:+.1%} of EBIT | "
          f"API +15% -> {agp_api['pct_of_ebit']:+.1%} of EBIT")


def test_contribution_margins_differ_by_model():
    print("\nContribution margin varies by BUSINESS MODEL, not sector label")
    for k in ("Dairy processing", "Dairy integrated", "Dairy farming"):
        check(k in CONTRIBUTION_MARGIN, f"'{k}' has its own contribution margin")
    check(CONTRIBUTION_MARGIN["Dairy farming"]
          > CONTRIBUTION_MARGIN["Dairy processing"],
          "farming margin > processing margin (different economics)")


def test_bridge_validation_rejects_bad_extractions():
    print("\nBridge validation — rejects what would poison the engine")
    ok, _ = validate_observation({
        "driver_id": "cement_dispatch_north", "as_of": "2026-07-31",
        "value": 2.41, "unit": "mn tons", "yoy_change": -0.123,
        "confidence": 0.9})
    check(ok, "well-formed observation accepted")

    bad, why = validate_observation({
        "driver_id": "cement_dispatch_north", "as_of": "2026-07-31",
        "value": 2410000, "unit": "mn tons", "confidence": 0.9})
    check(not bad, f"units error rejected: {why[:60]}")

    bad, why = validate_observation({
        "driver_id": "hsd_price", "as_of": "2026-08-16", "value": 289.4,
        "unit": "PKR/litre", "yoy_change": 12.3, "confidence": 0.9})
    check(not bad, f"percentage-as-fraction error rejected: {why[:60]}")

    bad, why = validate_observation({
        "driver_id": "milk_price_made_up", "as_of": "2026-07-31",
        "value": 1.0, "confidence": 0.9})
    check(not bad, f"hallucinated driver_id rejected: {why[:50]}")

    bad, why = validate_observation({
        "driver_id": "hsd_price", "as_of": "August 2026", "value": 289.4,
        "unit": "PKR/litre", "confidence": 0.9})
    check(not bad, f"malformed date rejected: {why[:50]}")

    bad, why = validate_observation({
        "driver_id": "hsd_price", "as_of": "2026-08-16", "value": 289.4,
        "unit": "PKR/gallon", "confidence": 0.9})
    check(not bad, f"unit mismatch rejected: {why[:60]}")

    bad, why = validate_observation({
        "driver_id": "brent_crude", "as_of": "2026-08-16", "value": 72.0,
        "unit": "USD/bbl", "confidence": 0.2})
    check(not bad, f"low-confidence extraction rejected: {why[:50]}")


def main():
    if os.path.exists("psxwatch.db"):
        os.remove("psxwatch.db")
    print("seeded exposures:", seed())
    test_dairy_value_chain_signs()
    test_dairy_demand_shock_all_three()
    test_loose_milk_substitution_positive()
    test_pkr_has_no_market_wide_sign()
    test_pharma_regulated_price()
    test_contribution_margins_differ_by_model()
    test_bridge_validation_rejects_bad_extractions()

    passed, total = sum(_results), len(_results)
    print(f"\n{passed}/{total} checks passed")
    if os.path.exists("psxwatch.db"):
        os.remove("psxwatch.db")
    return passed == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if main() else 1)
