"""
Verification pipeline tests.

Central claim under test: derivation arithmetic lives in code, and the pipeline
refuses to launder an unsupported number into a "verified" exposure.

The fabrication case is the important one. Pakistani cement companies typically
disclose LOCAL vs EXPORT revenue, not NORTH vs SOUTH. A model asked for a
north/south split will often produce one anyway by reasoning from plant
locations — which is an estimate wearing a citation. The challenger's job is to
catch that, and `verify_from_report` must HALT rather than derive from it.

Run:  python -m psxwatch.test_verify
"""

import os

from .exposure import seed
from .verify import (derive_exposures, reconcile, MATERIAL_DIVERGENCE,
                     SEGMENT_DRIVER_MAP, COST_DRIVER_MAP)

_results = []


def check(cond, label):
    _results.append(bool(cond))
    print(f"  [{'PASS' if cond else 'FAIL'}] {label}")
    return cond


# A realistic cement extraction: local/export disclosed, NO north/south split.
CEMENT_EXTRACTION = {
    "ticker": "MLCF", "financial_year": "FY2025", "basis": "unconsolidated",
    "source_document": "MLCF_AR2025.pdf",
    "total_revenue": 62000.0,
    "segments": [
        {"name": "Local sales", "dimension": "geography", "revenue": 55800.0,
         "page": "88", "quote": "Local sales for the year"},
        {"name": "Export sales", "dimension": "geography", "revenue": 6200.0,
         "page": "88", "quote": "Export sales for the year"},
    ],
    "total_cost_of_sales": 48000.0,
    "cost_of_sales": [
        {"line": "Coal consumed", "amount": 15360.0, "page": "91",
         "quote": "Coal consumed during the year"},
        {"line": "Packing material", "amount": 3840.0, "page": "91",
         "quote": "Packing material consumed"},
        {"line": "Fuel and power", "amount": 2880.0, "page": "91",
         "quote": "Fuel and power charges"},
        {"line": "Salaries and wages", "amount": 4200.0, "page": "91",
         "quote": "Salaries, wages and benefits"},
    ],
    "not_disclosed": [
        "Local sales are not disaggregated between North and South zones"],
}


def test_derivation_is_arithmetic_in_code():
    print("\nDerivation arithmetic happens in code")
    d = derive_exposures(CEMENT_EXTRACTION, sector_hint="Cement")
    by = {(x.driver_id, x.kind): x for x in d}

    exp = by.get(("cement_exports", "revenue_share"))
    check(exp is not None, "export revenue share derived")
    check(abs(exp.value - 0.10) < 1e-6,
          f"6,200 / 62,000 = {exp.value:.4f} (expected 0.1000)")
    check("6,200" in exp.derivation and "62,000" in exp.derivation,
          "derivation string shows the actual division performed")

    coal = by.get(("coal_price_imported", "cost_share"))
    check(coal is not None, "coal cost share derived")
    check(abs(coal.value - 0.32) < 1e-6,
          f"15,360 / 48,000 = {coal.value:.4f} (expected 0.3200)")

    pack = by.get(("packaging_cost_index", "cost_share"))
    check(pack is not None and abs(pack.value - 0.08) < 1e-6,
          f"packing 3,840 / 48,000 = {pack.value:.4f}")

    check(all(x.page and x.quote for x in d),
          "every derived exposure carries a page and a quote")


def test_refuses_to_invent_undisclosed_split():
    print("\nRefuses to fabricate a split the report does not disclose")
    d = derive_exposures(CEMENT_EXTRACTION, sector_hint="Cement")
    ids = {x.driver_id for x in d}
    check("cement_dispatch_north" not in ids,
          "NO north exposure derived — report only splits local/export")
    check("cement_dispatch_south" not in ids, "NO south exposure derived")
    check(any("North and South" in n for n in CEMENT_EXTRACTION["not_disclosed"]),
          "the gap is explicitly recorded in not_disclosed")
    print("    -> the standing north/south PRIOR stays a prior; this document "
          "cannot confirm it")


def test_reconciliation_flags_divergence():
    print("\nReconciliation against standing priors")
    d = derive_exposures(CEMENT_EXTRACTION, sector_hint="Cement")
    rows = reconcile("MLCF", d)
    by = {(r["driver_id"], r["kind"]): r for r in rows}

    coal = by.get(("coal_price_imported", "cost_share"))
    check(coal is not None, "coal reconciled against prior")
    # Seeded MLCF coal prior is 0.30; derived is 0.32 -> 6.7% divergence
    check(coal["prior"] == 0.30, f"prior was {coal['prior']}")
    check(coal["status"] == "confirmed",
          f"6.7% gap is within {MATERIAL_DIVERGENCE:.0%} tolerance -> confirmed")

    # Diesel: prior 0.06, derived from 'Fuel and power' 2,880/48,000 = 0.06
    fuel = by.get(("hsd_price", "cost_share"))
    check(fuel is not None, "fuel line mapped to diesel driver")

    unver = [r for r in rows if r["status"] == "unverifiable"]
    check(len(unver) > 0,
          f"{len(unver)} standing priors NOT evidenced by this document")
    north = next((r for r in unver if r["driver_id"] == "cement_dispatch_north"),
                 None)
    check(north is not None,
          "north/south prior explicitly flagged UNVERIFIABLE from this report")
    check("elsewhere" in (north["action"] or "") or "APCMA" in (north["action"] or ""),
          "action names where to source it instead")


def test_material_divergence_triggers_revision():
    print("\nMaterial divergence triggers revision, not silent acceptance")
    bad = dict(CEMENT_EXTRACTION)
    bad["cost_of_sales"] = [
        {"line": "Coal consumed", "amount": 24000.0, "page": "91",
         "quote": "Coal consumed"},
    ]
    d = derive_exposures(bad, sector_hint="Cement")
    rows = reconcile("MLCF", d)
    coal = next(r for r in rows
                if r["driver_id"] == "coal_price_imported" and r["derived"])
    check(abs(coal["derived"] - 0.50) < 1e-6, "derived coal share 0.50")
    check(coal["divergence"] > MATERIAL_DIVERGENCE,
          f"divergence {coal['divergence']:.0%} exceeds "
          f"{MATERIAL_DIVERGENCE:.0%} threshold")
    check(coal["status"] == "revised", "status = revised")
    check("promote" in coal["action"],
          "action is to promote the document-derived value over the prior")


def test_dairy_cost_mapping():
    print("\nDairy cost lines map to the right drivers")
    ffl = {
        "ticker": "FFL", "financial_year": "FY2025",
        "source_document": "FFL_AR2025.pdf",
        "total_revenue": 24000.0, "segments": [],
        "total_cost_of_sales": 20000.0,
        "cost_of_sales": [
            {"line": "Raw milk purchased", "amount": 11000.0, "page": "63",
             "quote": "Raw milk purchased during the year"},
            {"line": "Packing material consumed", "amount": 3600.0,
             "page": "63", "quote": "Packing material consumed"},
        ],
    }
    d = derive_exposures(ffl, sector_hint="Dairy processing")
    by = {x.driver_id: x for x in d}
    check("raw_milk_price" in by, "raw milk mapped to raw_milk_price driver")
    check(abs(by["raw_milk_price"].value - 0.55) < 1e-6,
          f"11,000 / 20,000 = {by['raw_milk_price'].value:.4f}")
    check("packaging_cost_index" in by, "packing mapped to packaging driver")
    check(abs(by["packaging_cost_index"].value - 0.18) < 1e-6,
          f"3,600 / 20,000 = {by['packaging_cost_index'].value:.4f}")
    print("    -> matches the hand-entered FFL priors (0.55 / 0.18), which is "
          "mild reassurance, not proof")


def test_mapping_tables_are_conservative():
    print("\nMapping tables are deliberately conservative")
    check("local" not in SEGMENT_DRIVER_MAP,
          "'local sales' is NOT mapped — it spans both cement zones")
    check("export" in SEGMENT_DRIVER_MAP, "'export' IS mapped (unambiguous)")
    check("raw milk" in COST_DRIVER_MAP and "coal" in COST_DRIVER_MAP,
          "unambiguous cost lines mapped")
    unmapped = derive_exposures(
        {"ticker": "X", "total_revenue": 100.0, "total_cost_of_sales": 100.0,
         "segments": [{"name": "Local sales", "revenue": 90.0, "page": "1",
                       "quote": "q"}],
         "cost_of_sales": [{"line": "Other manufacturing overheads",
                            "amount": 40.0, "page": "1", "quote": "q"}]},
        sector_hint="Cement")
    check(len(unmapped) == 0,
          "ambiguous lines produce NO exposure rather than a guess")


def main():
    if os.path.exists("psxwatch.db"):
        os.remove("psxwatch.db")
    print("seeded exposures:", seed())
    test_derivation_is_arithmetic_in_code()
    test_refuses_to_invent_undisclosed_split()
    test_reconciliation_flags_divergence()
    test_material_divergence_triggers_revision()
    test_dairy_cost_mapping()
    test_mapping_tables_are_conservative()

    passed, total = sum(_results), len(_results)
    print(f"\n{passed}/{total} checks passed")
    if os.path.exists("psxwatch.db"):
        os.remove("psxwatch.db")
    return passed == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if main() else 1)
