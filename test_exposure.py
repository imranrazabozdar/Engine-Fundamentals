"""
Exposure engine tests.

The properties that matter here are not numeric accuracy — the coefficients are
priors and will change. They are STRUCTURAL:

  - stale drivers suppress rather than extrapolate
  - pass-through changes the SIGN, not just the size
  - volume shocks flow through at contribution margin, not net margin
  - relative impact ranks by exposure intensity, not company size
  - conflicting channels within one event are surfaced, not netted away silently
  - binary policy exposures refuse to invent a magnitude

Run:  python -m psxwatch.test_exposure
"""

import os

from .schema import Financials
from .drivers import Observation, record, latest, BY_ID
from .exposure import (seed, transmit, analyse_driver_shock, analyse_event,
                       exposures_for, companies_exposed_to, Exposure,
                       EVENT_TEMPLATES)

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
    "MLCF": mk("MLCF", 40000, 30000, 6000, 1500, 55, 1056),
    "LUCK": mk("LUCK", 90000, 62000, 20000, 2000, 1250, 293),
    "DGKC": mk("DGKC", 35000, 27000, 3500, 2200, 130, 438),
    "PSO":  mk("PSO", 1800000, 1720000, 18000, 9000, 380, 469),
    "EFERT": mk("EFERT", 120000, 78000, 28000, 1200, 195, 1335),
    "MTL":  mk("MTL", 30000, 23000, 5500, 200, 900, 39),
    "ATRL": mk("ATRL", 210000, 196000, 9000, 1800, 480, 106),
}
SECT = {"MLCF": "Cement", "LUCK": "Cement", "DGKC": "Cement", "PSO": "OMC",
        "EFERT": "Fertiliser", "MTL": "Autos", "ATRL": "Refining"}


def test_staleness():
    print("\nDriver staleness")
    record(Observation("cement_dispatch_north", "2026-07-31", 2.41, "mn tons",
                       yoy_change=-0.123, source="APCMA"))
    check(latest("cement_dispatch_north", "2026-08-26") is not None,
          "fresh observation (26 days old, limit 60) is returned")
    check(latest("cement_dispatch_north", "2026-12-01") is None,
          "stale observation (123 days old) is SUPPRESSED, not extrapolated")

    record(Observation("hsd_price", "2026-08-16", 289.4, "PKR/litre",
                       source="OGRA"))
    check(latest("hsd_price", "2026-08-26") is not None,
          "diesel price within 20-day window returned")
    check(latest("hsd_price", "2026-10-01") is None,
          "diesel price beyond window suppressed")


def test_volume_shock_ranks_by_intensity():
    print("\nVolume shock — ranks by exposure intensity, not size")
    res = analyse_driver_shock("cement_dispatch_north", -0.123, FINS, SECT)
    by = {r["ticker"]: r for r in res}
    check(all(r["direction"] == "negative" for r in res),
          "all North-exposed cement names negative on a dispatch decline")
    check(abs(by["LUCK"]["ebit_impact_mid"]) > abs(by["MLCF"]["ebit_impact_mid"]),
          "LUCK has the larger ABSOLUTE impact (bigger company)")
    check(abs(by["MLCF"]["pct_of_ebit"]) > abs(by["LUCK"]["pct_of_ebit"]),
          "MLCF has the larger RELATIVE impact (95% vs 55% north exposure)")
    check(res[0]["ticker"] == "MLCF",
          "ranking is by relative impact — MLCF first")
    check("PSO" not in by, "unexposed company correctly absent")


def test_contribution_margin_not_net_margin():
    """
    A volume shock must flow at contribution margin. MLCF: 95% of Rs80,000mn
    annualised revenue = Rs76,000mn exposed; -12.3% = -Rs9,348mn revenue;
    at 35% cement contribution margin = -Rs3,272mn EBIT.
    """
    print("\nVolume shock flows at contribution margin")
    res = analyse_driver_shock("cement_dispatch_north", -0.123, FINS, SECT)
    mlcf = next(r for r in res if r["ticker"] == "MLCF")
    expected = 80000 * 0.95 * -0.123 * 0.35
    check(abs(mlcf["ebit_impact_mid"] - expected) < 1.0,
          f"MLCF EBIT impact {mlcf['ebit_impact_mid']:,.0f} matches "
          f"contribution-margin calc {expected:,.0f}")
    check(mlcf["ebit_impact_low"] != mlcf["ebit_impact_high"],
          "impact is a RANGE, not a point estimate")


def test_passthrough_flips_sign():
    """The core test: identical driver, identical direction, opposite signs."""
    print("\nPass-through determines SIGN, not just magnitude")
    res = analyse_driver_shock("hsd_price", 0.10, FINS, SECT)
    by = {}
    for r in res:
        by.setdefault(r["ticker"], []).append(r)

    cement = [r for r in res if r["ticker"] in ("MLCF", "DGKC", "LUCK")
              and r["ebit_impact_mid"] is not None]
    check(all(r["ebit_impact_mid"] < 0 for r in cement),
          "cement NEGATIVE on diesel rise (absorbs freight)")

    pso_elastic = [r for r in by.get("PSO", [])
                   if r["ebit_impact_mid"] and r["ebit_impact_mid"] > 0]
    check(len(pso_elastic) == 1,
          "PSO POSITIVE on the same diesel rise (inventory gains)")
    check(any("inventory" in c.lower() or "pass-through" in c.lower()
              for r in by.get("PSO", []) for c in r["caveats"]),
          "PSO's near-total pass-through is explained in caveats")


def test_binary_refuses_magnitude():
    print("\nBinary policy exposure refuses to invent a magnitude")
    res = analyse_driver_shock("refinery_policy_status", 1.0, FINS, SECT)
    atrl = next((r for r in res if r["ticker"] == "ATRL"), None)
    check(atrl is not None, "ATRL flagged as refinery-policy exposed")
    check(atrl["ebit_impact_mid"] is None,
          "no EBIT magnitude fabricated for a policy stage change")
    check(atrl["direction"] == "positive", "direction still stated")
    check(any("stall" in c.lower() or "not estimable" in c.lower()
              for c in atrl["caveats"]),
          "caveat notes policy frequently stalls before earnings move")


def test_prior_downgrades_confidence():
    print("\nHand-entered priors are downgraded and disclosed")
    res = analyse_driver_shock("cement_dispatch_north", -0.10, FINS, SECT)
    mlcf = next(r for r in res if r["ticker"] == "MLCF")
    check(mlcf["confidence"] < 0.5, f"confidence penalised to {mlcf['confidence']}")
    check(any("PRIOR" in c or "prior" in c for c in mlcf["caveats"]),
          "caveat discloses the exposure is unverified")


def test_flood_event_multichannel():
    print("\nFlood event — multi-channel, conflicting signs surfaced")
    res = analyse_event("major_flood", FINS, SECT)
    tickers = {c["ticker"] for c in res["companies"]}
    check("MTL" in tickers, "tractors (rural income) captured")
    check("EFERT" in tickers, "fertiliser offtake captured")
    check(any(c["ticker"] in ("MLCF", "DGKC", "LUCK")
              for c in res["companies"]), "cement construction halt captured")
    check(any(c["n_channels"] > 1 for c in res["companies"]),
          "at least one company hit through multiple channels")
    check(any("REVERSES" in n or "reconstruction" in n
              for n in res["structural_notes"]),
          "structural note flags the cement demand REVERSAL at longer horizons")
    print("\n  Top flood-exposed by relative EBIT impact:")
    for c in res["companies"][:5]:
        pct = c["net_pct_of_ebit"]
        print(f"    {c['ticker']:6} {pct:+7.1%} of EBIT  "
              f"channels={c['n_channels']}  conf={c['mean_confidence']}"
              + ("  [CONFLICTING SIGNS]" if c["conflicting_channels"] else ""))


def test_hormuz_sign_symmetry():
    """
    Companies exposed ONLY through drivers present in both templates must invert.

    Companies with an asymmetric channel must NOT be required to invert — and
    that asymmetry is deliberate, not a modelling bug. The disruption template
    includes a PKR devaluation; the normalisation template does not, because
    currencies do not snap back when a shipping lane reopens. PSO consequently
    reads negative in BOTH directions: its FX loss on import payables swamps the
    inventory gain. That is a real finding, and a naive symmetry assumption would
    have hidden it.
    """
    print("\nHormuz disruption vs normalisation — conditional sign inversion")
    up = analyse_event("hormuz_disruption", FINS, SECT)
    down = analyse_event("hormuz_normalisation", FINS, SECT)
    shared = (set(EVENT_TEMPLATES["hormuz_disruption"]["shocks"])
              & set(EVENT_TEMPLATES["hormuz_normalisation"]["shocks"]))

    u = {c["ticker"]: c for c in up["companies"]}
    d = {c["ticker"]: c for c in down["companies"]}
    common = [t for t in u if t in d and u[t]["net_pct_of_ebit"]
              and d[t]["net_pct_of_ebit"]]
    check(len(common) > 0, f"companies in both scenarios: {sorted(common)}")

    symmetric, asymmetric = [], []
    for t in common:
        drivers_used = {c["driver_id"] for c in u[t]["channels"]} | \
                       {c["driver_id"] for c in d[t]["channels"]}
        (symmetric if drivers_used <= shared else asymmetric).append(t)

    check(len(symmetric) > 0, f"symmetric-exposure names: {sorted(symmetric)}")
    for t in symmetric:
        check((u[t]["net_pct_of_ebit"] > 0) != (d[t]["net_pct_of_ebit"] > 0),
              f"{t} sign inverts (exposed only via shared drivers)")

    check("PSO" in asymmetric,
          "PSO correctly identified as asymmetrically exposed (FX channel)")
    check((u["PSO"]["net_pct_of_ebit"] < 0) and (d["PSO"]["net_pct_of_ebit"] < 0),
          "PSO negative in BOTH directions — FX loss dominates inventory gain")
    print(f"    PSO: disruption {u['PSO']['net_pct_of_ebit']:+.1%}, "
          f"normalisation {d['PSO']['net_pct_of_ebit']:+.1%} — "
          "asymmetric by design, not a bug")


def main():
    if os.path.exists("psxwatch.db"):
        os.remove("psxwatch.db")
    print("seeded exposures:", seed())
    test_staleness()
    test_volume_shock_ranks_by_intensity()
    test_contribution_margin_not_net_margin()
    test_passthrough_flips_sign()
    test_binary_refuses_magnitude()
    test_prior_downgrades_confidence()
    test_flood_event_multichannel()
    test_hormuz_sign_symmetry()

    passed, total = sum(_results), len(_results)
    print(f"\n{passed}/{total} checks passed")
    if os.path.exists("psxwatch.db"):
        os.remove("psxwatch.db")
    return passed == total


if __name__ == "__main__":
    import sys
    sys.exit(0 if main() else 1)
