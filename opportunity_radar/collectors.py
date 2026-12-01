"""Zero-key collectors. Each returns a list of normalised items or raises CollectorError.

Item keys: source, external_id, title, url, summary, published_at (unix seconds or None),
           and optional numeric fields used by the scorer (see scorer.py).
A failing source is reported and skipped. One bad source never stops the scan.
"""
from __future__ import annotations

from datetime import datetime, timezone

import requests

TIMEOUT = (5, 15)  # connect, read seconds
UA = {"User-Agent": "opportunity-radar/0.1 (public data, no key)"}

RAISES_URL = "https://api.llama.fi/raises"
PROTOCOLS_URL = "https://api.llama.fi/protocols"
POLYMARKET_URL = "https://gamma-api.polymarket.com/markets?closed=false&limit=50"
HN_URL = "https://hn.algolia.com/api/v1/search_by_date?tags=show_hn&hitsPerPage=30"


class CollectorError(RuntimeError):
    """A source could not be read. The message is safe to print."""


def _get_json(url: str):
    try:
        r = requests.get(url, headers=UA, timeout=TIMEOUT)
    except requests.Timeout as e:
        raise CollectorError("timeout") from e
    except requests.RequestException as e:
        raise CollectorError(f"network error: {type(e).__name__}") from e
    if r.status_code == 402:
        raise CollectorError("HTTP 402: this endpoint now requires a paid plan")
    if r.status_code == 429:
        raise CollectorError("HTTP 429: rate limited")
    if r.status_code >= 400:
        raise CollectorError(f"HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError as e:
        raise CollectorError("response was not JSON") from e


def _to_ts(value) -> int | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return int(dt.replace(tzinfo=dt.tzinfo or timezone.utc).timestamp())
    except ValueError:
        return None


def _f(v) -> float | None:
    try:
        return None if v in (None, "") else float(v)
    except (TypeError, ValueError):
        return None


def parse_raises(payload) -> list[dict]:
    rows = payload.get("raises", []) if isinstance(payload, dict) else payload
    out = []
    for r in rows or []:
        name = r.get("name")
        date = _to_ts(r.get("date"))
        if not name:
            continue
        leads = ", ".join(r.get("leadInvestors") or []) if isinstance(r.get("leadInvestors"), list) else ""
        out.append({"source": "defillama_raises", "external_id": f"{name}:{date}:{r.get('round')}",
                    "title": f"{name} raised {_f(r.get('amount')) or 0:.1f}M ({r.get('round') or 'round'})",
                    "url": r.get("source") if isinstance(r.get("source"), str) else None,
                    "summary": f"sectors: {', '.join(r.get('sectors') or [])}; leads: {leads}",
                    "published_at": date, "amount_musd": _f(r.get("amount")),
                    "has_lead": bool(leads)})
    return out


def parse_protocols(payload) -> list[dict]:
    out = []
    for p in payload or []:
        slug, name = p.get("slug"), p.get("name")
        if not slug or not name:
            continue
        listed = _to_ts(p.get("listedAt"))
        project_url = p.get("url") if isinstance(p.get("url"), str) and p.get("url") else None
        out.append({"source": "defillama_protocols", "external_id": slug,
                    "title": f"New protocol listed: {name}",
                    # the source's own URL when it has one, otherwise the DefiLlama page
                    "url": project_url or f"https://defillama.com/protocol/{slug}",
                    "url_verified": project_url is not None,
                    "summary": (p.get("description") or "")[:300]
                    + f" | category: {p.get('category') or 'n/a'}",
                    "published_at": listed, "listed_at": listed, "tvl_usd": _f(p.get("tvl")),
                    "category": p.get("category") or ""})
    return out


def parse_polymarket(payload) -> list[dict]:
    out = []
    for m in payload or []:
        mid, q = m.get("id"), m.get("question")
        if not mid or not q:
            continue
        bid, ask = _f(m.get("bestBid")), _f(m.get("bestAsk"))
        liq = _f(m.get("liquidityNum"))
        if liq is None:
            liq = _f(m.get("liquidity"))
        out.append({"source": "polymarket", "external_id": str(mid), "title": q,
                    "url": f"https://polymarket.com/event/{m['slug']}" if m.get("slug") else None,
                    "summary": (m.get("description") or "")[:300],
                    "published_at": _to_ts(m.get("createdAt")), "liquidity_usd": liq,
                    "spread": (ask - bid) if (ask is not None and bid is not None) else None})
    return out


def parse_hn(payload) -> list[dict]:
    out = []
    for h in (payload or {}).get("hits", []):
        oid, title = h.get("objectID"), h.get("title")
        if not oid or not title:
            continue
        out.append({"source": "hn_show", "external_id": str(oid), "title": title,
                    "url": h.get("url") or f"https://news.ycombinator.com/item?id={oid}",
                    "summary": f"points {h.get('points') or 0}, comments {h.get('num_comments') or 0}",
                    "published_at": _to_ts(h.get("created_at_i")),
                    "points": int(h.get("points") or 0)})
    return out


def collect_all(fetchers=None) -> tuple[list[dict], dict]:
    """Run every source. Returns (items, status) where status maps source -> 'ok' or the error."""
    fetchers = fetchers or {
        "defillama_raises": lambda: parse_raises(_get_json(RAISES_URL)),
        "defillama_protocols": lambda: parse_protocols(_get_json(PROTOCOLS_URL)),
        "polymarket": lambda: parse_polymarket(_get_json(POLYMARKET_URL)),
        "hn_show": lambda: parse_hn(_get_json(HN_URL)),
    }
    items, status = [], {}
    for name, fn in fetchers.items():
        try:
            got = fn()
            items.extend(got)
            status[name] = f"ok ({len(got)} items)"
        except CollectorError as e:
            status[name] = f"skipped: {e}"
        except Exception as e:  # keep the scan alive for any unexpected parser failure
            status[name] = f"skipped: {type(e).__name__}"
    return items, status
