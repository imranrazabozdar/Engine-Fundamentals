"""Daily Google Trends snapshot for tool-search terms, by country.

Best-effort: pytrends uses an unofficial endpoint and can be rate-limited.
Writes site/trends.json (public, no secrets). Failures exit 0 so the
daily page still deploys.

Usage: python3 scripts/trends_job.py site/trends.json
"""
from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

TERMS = ["honeypot checker", "rug pull checker", "token scanner", "is this token safe",
         "crypto rug checker", "token security check"]
COUNTRIES = {"US": "United States", "GB": "United Kingdom", "KR": "South Korea", "JP": "Japan",
             "BR": "Brazil", "RU": "Russia", "ES": "Spain", "TR": "Turkey", "ID": "Indonesia",
             "VN": "Vietnam", "IN": "India", "TH": "Thailand", "PH": "Philippines", "NG": "Nigeria",
             "CN": "China", "TW": "Taiwan", "DE": "Germany", "FR": "France", "MX": "Mexico"}
PAUSE = 6  # seconds between requests, to avoid rate limits


def fetch(pytrends_cls=None) -> dict:
    if pytrends_cls is None:
        from pytrends.request import TrendReq as pytrends_cls
    pt = pytrends_cls(hl="en-US", tz=0, timeout=(10, 25))
    result = {"terms": {}}
    for term in TERMS:
        try:
            pt.build_payload([term], timeframe="today 3-m", geo="")
            over = pt.interest_over_time()
            recent = int(over[term].tail(4).mean()) if not over.empty else 0
            time.sleep(PAUSE)
            pt.build_payload([term], timeframe="today 3-m", geo="")
            by_geo = pt.interest_by_region(resolution="COUNTRY", inc_low_vol=False)
            ranked = by_geo[term].sort_values(ascending=False) if not by_geo.empty else []
            countries = [{"code": c, "name": COUNTRIES.get(c, c), "interest": int(v)}
                         for c, v in ranked.head(15).items() if v > 0]
            result["terms"][term] = {"recentInterest": recent, "topCountries": countries}
        except Exception as e:  # keep going: one term failing should not stop the rest
            result["terms"][term] = {"error": type(e).__name__}
        time.sleep(PAUSE)
    result["fetchedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return result


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "site/trends.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        data = fetch()
    except Exception as e:
        print(f"trends skipped: {type(e).__name__}")
        return
    out.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    ok = sum(1 for v in data["terms"].values() if "error" not in v)
    print(f"wrote {out} with {ok}/{len(TERMS)} terms")


if __name__ == "__main__":
    main()
