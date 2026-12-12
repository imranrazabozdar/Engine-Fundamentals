"""Track record of the new-pairs feed Actor from its own run history.

Reads every succeeded run's dataset via the Apify API (token injected by the
environment or APIFY_TOKEN), keeps each token's first risk level and its
latest outcome, and prints outcome rates per first risk level as JSON.

Usage: python3 scripts/feed_track_record.py [actor_id] [min_hours]
"""
from __future__ import annotations

import json
import os
import sys
from collections import defaultdict

import requests

API = "https://api.apify.com/v2"
ACTOR = "Gmbw0AfpgmKft31N2"
BAD = ("liquidity_removed", "honeypot", "severe_drop")


def _get(path, **params):
    headers = {}
    if os.environ.get("APIFY_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['APIFY_TOKEN']}"
    r = requests.get(API + path, params=params, headers=headers, timeout=60)
    r.raise_for_status()
    return r.json()


def runs(actor):
    out, offset = [], 0
    while True:
        page = _get(f"/acts/{actor}/runs", status="SUCCEEDED", limit=1000, offset=offset)["data"]
        out += page["items"]
        if len(page["items"]) < 1000:
            return out
        offset += 1000


def aggregate(rows, min_hours: float = 12.0) -> dict:
    """rows: dataset items in run order. Uses first-seen risk and latest outcome."""
    first, last = {}, {}
    for r in rows:
        key = f"{r['chain']}:{r['tokenAddress']}"
        first.setdefault(key, r)
        if r.get("outcome"):
            last[key] = r
    by = defaultdict(lambda: defaultdict(int))
    for key, r in last.items():
        age_h = (r.get("firstSeenAt") and (r_time(r) - r["firstSeenAt"]) / 3600) or 0
        if age_h < min_hours:
            continue
        level = first[key]["riskLevel"]
        by[level]["tracked"] += 1
        by[level][r["outcome"]] += 1
        by[level]["bad"] += r["outcome"] in BAD
    return {lvl: {**v, "bad_pct": round(v["bad"] / v["tracked"] * 100, 1)}
            for lvl, v in by.items()}


def r_time(r) -> float:
    return r.get("_runAt") or r.get("firstSeenAt") or 0


def main():
    actor = sys.argv[1] if len(sys.argv) > 1 else ACTOR
    min_hours = float(sys.argv[2]) if len(sys.argv) > 2 else 12.0
    rows = []
    for run in sorted(runs(actor), key=lambda x: x["startedAt"]):
        from datetime import datetime
        ts = datetime.fromisoformat(run["startedAt"].replace("Z", "+00:00")).timestamp()
        for item in _get(f"/datasets/{run['defaultDatasetId']}/items", clean=1):
            item["_runAt"] = ts
            rows.append(item)
    result = aggregate(rows, min_hours)
    print(json.dumps({"runs": len(runs(actor)), "rows": len(rows),
                      "tokens": len({(r['chain'], r['tokenAddress']) for r in rows}),
                      "min_hours_tracked": min_hours, "by_first_risk_level": result}, indent=2))


if __name__ == "__main__":
    main()
