"""Build the public daily risk page (site/index.html).

Data: the new-pairs feed Actor's runs from the last 24 hours plus its full
track record, read from the Apify API when APIFY_TOKEN is set. Without a
token it scores the newest pairs live with defi_risk.feed (no track record).

Usage: python3 scripts/build_site.py [out_dir]
"""
from __future__ import annotations

import html
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

AUDITOR_URL = "https://apify.com/rocky_skewer/defi-contract-risk-auditor"
FEED_URL = "https://apify.com/rocky_skewer/new-pairs-risk-feed"
SITE_URL = "https://imranrazabozdar.github.io/Engine-Fundamentals/"
MAX_ROWS = 40
LEVEL_ORDER = {"high": 0, "medium": 1, "low": 2}


def from_apify() -> tuple[list[dict], dict | None]:
    import feed_track_record as tr
    runs = sorted(tr.runs(tr.ACTOR), key=lambda r: r["startedAt"])
    rows, cutoff = [], time.time() - 86400
    for run in runs:
        ts = datetime.fromisoformat(run["startedAt"].replace("Z", "+00:00")).timestamp()
        for item in tr._get(f"/datasets/{run['defaultDatasetId']}/items", clean=1):
            item["_runAt"] = ts
            rows.append(item)
    latest = {}
    for r in rows:
        if r["_runAt"] >= cutoff:
            latest[(r["chain"], r["tokenAddress"])] = r
    return list(latest.values()), {"runs": len(runs), "levels": tr.aggregate(rows, 12.0)}


def live() -> tuple[list[dict], None]:
    from defi_risk import feed
    return feed.run_feed(list(feed.FEED_CHAINS), 20, 5000, {}), None


def esc(v) -> str:
    return html.escape("" if v is None else str(v))


def fmt_num(v, suffix="") -> str:
    return "–" if v is None else f"{v:,.0f}{suffix}"


def track_table(track: dict | None) -> str:
    if not track or not track["levels"]:
        return ("<p class=muted>The track record appears once tokens have been followed for at "
                "least 12 hours. It is published as measured, good or bad.</p>")
    rows = []
    for lvl in ("high", "medium", "low"):
        v = track["levels"].get(lvl)
        if not v:
            continue
        rows.append(f"<tr><td><span class='pill {lvl}'>{lvl}</span></td><td>{v['tracked']}</td>"
                    f"<td>{v.get('liquidity_removed', 0) + v.get('honeypot', 0)}</td>"
                    f"<td>{v.get('price_collapse', 0)}</td><td><b>{v['bad_pct']}%</b></td></tr>")
    return ("<table><thead><tr><th>Risk when first seen</th><th>Tokens followed</th>"
            "<th>Liquidity pulled / honeypot</th><th>Price collapse</th>"
            "<th>Bad outcome rate</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>"
            f"<p class=muted>From {track['runs']} hourly runs; tokens followed for at least 12 hours. "
            "Bad outcome = liquidity removed, honeypot or severe drop.</p>")


def pair_rows(rows: list[dict]) -> str:
    rows = sorted(rows, key=lambda r: (LEVEL_ORDER.get(r.get("riskLevel"), 3), -(r.get("riskScore") or 0)))
    out = []
    for r in rows[:MAX_ROWS]:
        addr = r.get("tokenAddress", "")
        short = addr[:6] + "…" + addr[-4:]
        outcome = (r.get("outcome") or "").replace("_", " ") or "new"
        reasons = "; ".join(r.get("reasons") or []) or "no red flags found"
        out.append(
            f"<tr><td><span class='pill {esc(r.get('riskLevel'))}'>{esc(r.get('riskLevel'))}</span> "
            f"{esc(fmt_num(r.get('riskScore')))}</td><td>{esc(r.get('chain'))}</td>"
            f"<td><a href='{esc(r.get('dexscreenerUrl'))}' rel=nofollow>{esc(short)}</a></td>"
            f"<td>{esc(reasons)}</td><td>${esc(fmt_num(r.get('liquidityUsd')))}</td>"
            f"<td>{esc(outcome)}</td></tr>")
    return "".join(out)


CHECK_BOX = """
<h2>Check any token</h2>
<p>Paste a contract address to open it in the scanner. Paste it into the Actor's input (on Apify, Run → Input), with the chain: <code>eth</code>, <code>bsc</code>, <code>base</code> or <code>sol</code>.</p>
<div class=check>
<label>Chain <select id=chain><option>bsc</option><option>eth</option><option>base</option><option>sol</option></select></label>
<label>Address <input id=addr placeholder="0x… or Solana mint" autocomplete=off></label>
<p id=msg class=muted></p>
<button type=button id=copy>Copy input for the scanner</button>
<p class=cta><a href="{auditor}" target=_blank rel=noopener>Open the scanner on Apify</a></p>
</div>
<script>
(function(){{
  var chain=document.getElementById('chain'), addr=document.getElementById('addr'),
      msg=document.getElementById('msg'), btn=document.getElementById('copy');
  function valid(){{
    var a=addr.value.trim(), c=chain.value;
    if(c==='sol') return /^[1-9A-HJ-NP-Za-km-z]{{32,44}}$/.test(a);
    return /^0x[0-9a-fA-F]{{40}}$/.test(a);
  }}
  addr.addEventListener('input', function(){{
    msg.textContent = addr.value.trim() === '' ? '' : (valid() ? 'Looks like a valid address.' : 'That does not look like a valid address for this chain.');
  }});
  btn.addEventListener('click', function(){{
    if(!valid()){{ msg.textContent='Enter a valid address first.'; return; }}
    var s=JSON.stringify({{contracts:[{{chain:chain.value,address:addr.value.trim()}}]}});
    if(navigator.clipboard) navigator.clipboard.writeText(s).then(function(){{ msg.textContent='Copied. Paste it into the scanner input.'; }});
    else msg.textContent=s;
  }});
}})();
</script>
"""

CARDS_BLOCK = """
<h2>Share cards</h2>
<p class=muted>Today's highest-risk tokens as images. Save and share with the link above.</p>
<div class=cards2>{items}</div>
"""


def render(rows: list[dict], track: dict | None, now: datetime, cards: list[str] | None = None) -> str:
    counts = {l: sum(1 for r in rows if r.get("riskLevel") == l) for l in ("high", "medium", "low")}
    data = json.dumps({"@context": "https://schema.org", "@type": "Dataset",
                       "name": "Daily new token pairs risk report",
                       "description": "New DexScreener token pairs on Ethereum, BNB Chain, Base and Solana with risk scores and tracked outcomes.",
                       "dateModified": now.isoformat(), "url": FEED_URL})
    cards_html = ""
    if cards:
        items = "".join(f"<a href='cards/{c}'><img src='cards/{c}' alt='High-risk token card' loading=lazy></a>" for c in cards)
        cards_html = CARDS_BLOCK.format(items=items)
    check_html = CHECK_BOX.format(auditor=AUDITOR_URL)
    return f"""<!doctype html>
<html lang=en><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1">
<meta name="google-site-verification" content="vikWqYVILnaNch1yDNGXOXltP4XEO1XHIdTJ2DHkqsg">
<title>Daily new token risk report</title>
<meta name=description content="Today's new token pairs on Ethereum, BNB Chain, Base and Solana with honeypot, hidden owner and rug pull risk signals, plus a measured track record. Updated daily.">
<script type="application/ld+json">{data}</script>
<style>
:root{{--bg:#fff;--fg:#0f172a;--muted:#64748b;--line:#e2e8f0;--card:#f8fafc;--hi:#dc2626;--md:#d97706;--lo:#16a34a;--acc:#2563eb}}
@media (prefers-color-scheme:dark){{:root{{--bg:#0f172a;--fg:#e2e8f0;--muted:#94a3b8;--line:#1e293b;--card:#111c33;--hi:#f87171;--md:#fbbf24;--lo:#4ade80;--acc:#60a5fa}}}}
body{{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}}
main{{max-width:1000px;margin:0 auto;padding:24px 16px}}
h1{{font-size:1.6rem;margin:.2em 0}} h2{{margin-top:2em}}
.muted{{color:var(--muted);font-size:.9rem}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:16px 0}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px}}
.card b{{font-size:1.6rem;display:block}}
.tw{{overflow-x:auto}} table{{border-collapse:collapse;width:100%;font-size:.9rem}}
th,td{{text-align:left;padding:8px;border-bottom:1px solid var(--line);vertical-align:top}}
.pill{{display:inline-block;padding:1px 8px;border-radius:99px;font-size:.8rem;font-weight:600;color:#fff}}
.pill.high{{background:var(--hi)}}.pill.medium{{background:var(--md)}}.pill.low{{background:var(--lo)}}
a{{color:var(--acc)}} .check{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px;display:grid;gap:10px}}
.check label{{display:grid;gap:4px;font-size:.9rem}} .check input,.check select{{font:inherit;padding:8px;border-radius:6px;border:1px solid var(--line);background:var(--bg);color:var(--fg)}}
.check button{{font:inherit;padding:10px;border-radius:8px;border:0;background:var(--acc);color:#fff;cursor:pointer}}
.cards2{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:12px}} .cards2 img{{width:100%;border-radius:8px;border:1px solid var(--line)}}
.cta a{{display:inline-block;margin:4px 8px 4px 0;padding:8px 14px;border:1px solid var(--acc);border-radius:8px;text-decoration:none}}
</style><!-- Cloudflare Web Analytics --><script type='module' src='https://static.cloudflareinsights.com/beacon.min.js' data-cf-beacon='{{"token": "2a2504ab7c644aeb882e7cca16bbfcc8"}}'></script><!-- End Cloudflare Web Analytics --></head><body><main>
<h1>Daily new token risk report</h1>
<p class=muted>Updated {now:%Y-%m-%d %H:%M} UTC · Ethereum, BNB Chain, Base, Solana · Not investment advice</p>
<div class=cards>
<div class=card><b>{len(rows)}</b>new pairs scored (24h)</div>
<div class=card><b style="color:var(--hi)">{counts['high']}</b>high risk</div>
<div class=card><b style="color:var(--md)">{counts['medium']}</b>medium risk</div>
<div class=card><b style="color:var(--lo)">{counts['low']}</b>low risk</div>
</div>
<p class=cta><a href="{FEED_URL}">Get this feed as an API</a><a href="{AUDITOR_URL}">Check any token</a></p>
{cards_html}
<h2>Track record</h2>
{track_table(track)}
<h2>New pairs, last 24 hours</h2>
<div class=tw><table><thead><tr><th>Risk</th><th>Chain</th><th>Token</th><th>Why</th><th>Liquidity</th><th>Outcome</th></tr></thead>
<tbody>{pair_rows(rows)}</tbody></table></div>
{check_html}
<h2>How it works</h2>
<p>Each new pair is checked for honeypot behaviour, hidden owners, owners who can change balances, changeable tax, unlocked liquidity and holder concentration that excludes DEX pools, locked and burn addresses. Solana tokens use RugCheck risks plus mint and freeze authority. Tokens are re-checked hourly for 7 days: <i>liquidity removed</i> means LP fell far more than the price explains; <i>price collapse</i> means holders sold.</p>
<p class=muted>Automated risk triage, not investment advice. A low score means fewer risk signals were found, not that a token is safe.</p>
</main></body></html>
"""


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "site")
    out.mkdir(parents=True, exist_ok=True)
    rows, track = from_apify() if os.environ.get("APIFY_TOKEN") else live()
    import share_cards
    cards = share_cards.build_cards(rows, out / "cards")
    import site_i18n as i18n
    now = datetime.now(timezone.utc)
    en_html = render(rows, track, now, cards).replace("<title>", i18n.hreflang_tags("en") + "\n<title>", 1)
    (out / "index.html").write_text(en_html)
    for code in i18n.LANGS:
        (out / code).mkdir(exist_ok=True)
        (out / code / "index.html").write_text(
            i18n.localise(en_html, code).replace(i18n.hreflang_tags("en"), i18n.hreflang_tags(code), 1))
    (out / "rss.xml").write_text(i18n.rss_xml(rows, now))
    (out / "sitemap.xml").write_text(i18n.sitemap_xml(now))
    (out / "robots.txt").write_text(f"User-agent: *\nAllow: /\nSitemap: {SITE_URL}sitemap.xml\n")
    print(f"wrote {out / 'index.html'} with {len(rows)} pairs; track record: {bool(track and track['levels'])}")


if __name__ == "__main__":
    main()
