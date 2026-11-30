"""python -m opportunity_radar.cli scan [--min-score 60] [--json] [--no-save]"""
from __future__ import annotations

import argparse
import json
import sys

from . import collectors, db, scorer


def run_scan(min_score: float, save: bool = True, fetchers=None, now: int | None = None,
             conn=None) -> dict:
    items, status = collectors.collect_all(fetchers)
    if conn is None and save:
        conn = db.connect()
    netnew, scored, spam = [], [], 0
    for item in items:
        score, reasons, flags = scorer.score_item(item, now)
        if "spam" in flags:
            spam += 1
        is_new = db.upsert(conn, item, score, reasons, now) if conn else True
        row = {**item, "score": score, "reasons": reasons, "net_new": is_new}
        scored.append(row)
        if is_new and score >= min_score:
            netnew.append(row)
    netnew.sort(key=lambda r: (-r["score"], -(r["published_at"] or 0)))
    return {"status": status, "items": len(items), "spam_filtered": spam,
            "net_new_qualifying": netnew[:25], "min_score": min_score}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="opportunity_radar")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="collect, score, deduplicate and print net-new items")
    s.add_argument("--min-score", type=float, default=60)
    s.add_argument("--json", action="store_true")
    s.add_argument("--no-save", action="store_true", help="do not write to the database")
    args = p.parse_args(argv)

    res = run_scan(args.min_score, save=not args.no_save)
    if args.json:
        print(json.dumps(res, indent=2, default=str))
        return 0
    print("Sources:")
    for name, st in res["status"].items():
        print(f"  {name:22s} {st}")
    print(f"Items collected: {res['items']}   spam filtered: {res['spam_filtered']}")
    print(f"Net-new items with score >= {args.min_score:g}: {len(res['net_new_qualifying'])}")
    for r in res["net_new_qualifying"]:
        print(f"  [{r['score']:5.1f}] {r['source']:20s} {r['title'][:90]}")
        if r.get("url"):
            print(f"          {r['url']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
