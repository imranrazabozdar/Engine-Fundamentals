"""Single-file HTML dashboard built from data/defi_risk.db.

Self-contained: inline CSS, inline JavaScript, inline SVG charts. No CDN, no external
requests. Every value from the database is HTML-escaped.
"""
from __future__ import annotations

import html
import time
from pathlib import Path

CSS = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;font:14px/1.45 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:#0d1117;color:#e6edf3}
header{padding:20px 24px;border-bottom:1px solid #30363d;background:#161b22}
h1{margin:0 0 4px;font-size:20px}
h2{font-size:16px;margin:28px 24px 8px}
.sub{color:#8b949e;font-size:12px}
.controls{display:flex;gap:10px;padding:14px 24px;flex-wrap:wrap}
input,select{background:#0d1117;color:#e6edf3;border:1px solid #30363d;border-radius:6px;padding:7px 10px;font:inherit}
input{min-width:260px}
table{width:calc(100% - 48px);margin:0 24px 8px;border-collapse:collapse;font-size:13px}
th,td{padding:7px 9px;border-bottom:1px solid #21262d;text-align:left;vertical-align:top}
th{color:#8b949e;font-weight:600;position:sticky;top:0;background:#0d1117}
td.num{text-align:right;font-variant-numeric:tabular-nums}
code{font:12px ui-monospace,SFMono-Regular,Menlo,monospace;color:#c9d1d9;word-break:break-all}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;font-weight:600}
.low{background:#0f3d1f;color:#56d364}.med{background:#3d2e0f;color:#e3b341}.high{background:#4a1518;color:#ff7b72}
.flag{background:#21262d;color:#f0883e;margin-right:4px}
.card{margin:12px 24px;padding:14px 16px;border:1px solid #30363d;border-radius:8px;background:#161b22}
.card h3{margin:0 0 6px;font-size:14px}
.stats{display:flex;gap:18px;flex-wrap:wrap;color:#8b949e;font-size:12px;margin-bottom:6px}
.stats b{color:#e6edf3}
svg{width:100%;height:160px;display:block}
.empty{padding:12px 24px;color:#8b949e}
"""

JS = """
(function(){
  var q=document.getElementById('q'), r=document.getElementById('risk');
  function apply(){
    var term=(q.value||'').toLowerCase(), level=r.value;
    document.querySelectorAll('[data-row]').forEach(function(el){
      var okText = !term || el.getAttribute('data-search').indexOf(term) !== -1;
      var okRisk = level==='all' || el.getAttribute('data-risk')===level;
      el.style.display = (okText && okRisk) ? '' : 'none';
    });
  }
  q.addEventListener('input', apply); r.addEventListener('change', apply);
})();
"""


def badge(level: str) -> str:
    return f'<span class="badge {level}">{level.upper()}</span>'


def risk_level(score: float | None) -> str:
    if score is None:
        return "med"
    if score < 20:
        return "low"
    if score <= 50:
        return "med"
    return "high"


def esc(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def fmt_num(v, digits=0) -> str:
    if v is None:
        return "n/a"
    try:
        return f"{float(v):,.{digits}f}"
    except (TypeError, ValueError):
        return esc(v)


def fmt_pct(v) -> str:
    return "n/a" if v is None else f"{float(v):.2f}%"


def svg_flow_chart(rows: list[dict], width: int = 960, height: int = 160) -> str:
    """Inline SVG: bars for daily net flow, line for cumulative net flow."""
    if not rows:
        return '<div class="sub">no daily data</div>'
    pad = 8
    vals = [float(r["cumulative_net"] or 0) for r in rows]
    nets = [float(r["net_flow"] or 0) for r in rows]
    lo = min(min(vals), min(nets), 0.0)
    hi = max(max(vals), max(nets), 0.0)
    span = (hi - lo) or 1.0
    n = len(rows)
    step = (width - 2 * pad) / max(n, 1)
    bw = max(step * 0.6, 1.0)

    def y(v: float) -> float:
        return pad + (hi - v) / span * (height - 2 * pad)

    zero = y(0.0)
    bars = []
    for i, v in enumerate(nets):
        x = pad + i * step + (step - bw) / 2
        top, bottom = (y(v), zero) if v >= 0 else (zero, y(v))
        color = "#56d364" if v >= 0 else "#ff7b72"
        bars.append(f'<rect x="{x:.1f}" y="{top:.1f}" width="{bw:.1f}" '
                    f'height="{max(bottom - top, 0.5):.1f}" fill="{color}" opacity="0.7"/>')
    pts = " ".join(f"{pad + i * step + step / 2:.1f},{y(v):.1f}" for i, v in enumerate(vals))
    return (f'<svg viewBox="0 0 {width} {height}" preserveAspectRatio="none" role="img" '
            f'aria-label="daily net flow and cumulative net flow">'
            f'<line x1="{pad}" x2="{width - pad}" y1="{zero:.1f}" y2="{zero:.1f}" '
            f'stroke="#30363d"/>{"".join(bars)}'
            f'<polyline points="{pts}" fill="none" stroke="#58a6ff" stroke-width="2"/></svg>')


def _latest_audits(conn):
    return conn.execute(
        "SELECT a.* FROM contract_audits a JOIN ("
        " SELECT address, chain, MAX(audited_at) AS mx FROM contract_audits GROUP BY address, chain"
        ") m ON a.address=m.address AND a.chain=m.chain AND a.audited_at=m.mx "
        "ORDER BY a.risk_score DESC").fetchall()


def _latest_pools(conn):
    return conn.execute(
        "SELECT p.* FROM pool_metrics p JOIN ("
        " SELECT token_address, chain, MAX(checked_at) AS mx FROM pool_metrics "
        " GROUP BY token_address, chain) m "
        "ON p.token_address=m.token_address AND p.chain=m.chain AND p.checked_at=m.mx "
        "ORDER BY p.lp_usd DESC").fetchall()


def _flows_by_protocol(conn) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for r in conn.execute("SELECT * FROM tvl_flows ORDER BY protocol_address, date"):
        out.setdefault(r["protocol_address"], []).append(dict(r))
    return out


def _audit_rows(audits) -> str:
    rows = []
    for a in audits:
        level = risk_level(a["risk_score"])
        privs = a["admin_privileges_json"] or "{}"
        search = " ".join(str(x or "") for x in (a["name"], a["address"], a["chain"],
                                                 a["yield_mechanism"])).lower()
        verified = "yes" if a["is_verified"] else ("no" if a["is_verified"] == 0 else "n/a")
        rows.append(
            f'<tr data-row data-risk="{level}" data-search="{esc(search)}">'
            f'<td>{esc(a["name"] or "unnamed")}</td><td><code>{esc(a["address"])}</code></td>'
            f'<td>{esc(a["chain"])}</td><td>{verified}</td>'
            f'<td>{esc(a["yield_mechanism"])}</td>'
            f'<td class="num">{fmt_num(a["risk_score"], 0)}</td>'
            f'<td>{badge(level)}</td><td><code>{esc(privs[:200])}</code></td></tr>')
    return "".join(rows) or '<tr><td colspan="8" class="empty">no audits yet</td></tr>'


def _pool_rows(pools) -> str:
    rows = []
    for p in pools:
        flags = []
        if p["is_honeypot"] == 1:
            flags.append("honeypot")
        if p["sell_tax_pct"] is not None and p["sell_tax_pct"] > 10:
            flags.append(f"sell tax {p['sell_tax_pct']:.1f}%")
        if p["is_mintable"] == 1:
            flags.append("mintable")
        if p["is_proxy"] == 1:
            flags.append("proxy")
        ratio = p["lp_to_mcap_ratio"]
        if flags or (ratio is not None and ratio < 0.05):
            level = "high" if p["is_honeypot"] == 1 else "med"
        else:
            level = "low"
        flag_html = "".join(f'<span class="badge flag">{esc(f)}</span>' for f in flags) or "none"
        search = " ".join(str(x or "") for x in (p["token_address"], p["chain"], p["pool_type"])).lower()
        rows.append(
            f'<tr data-row data-risk="{level}" data-search="{esc(search)}">'
            f'<td><code>{esc(p["token_address"])}</code></td><td>{esc(p["chain"])}</td>'
            f'<td>{esc(p["pool_type"] or "n/a")}</td>'
            f'<td class="num">{fmt_num(p["lp_usd"])}</td>'
            f'<td class="num">{fmt_num(p["market_cap_usd"])}</td>'
            f'<td class="num">{"n/a" if ratio is None else f"{ratio:.4f}"}</td>'
            f'<td class="num">{fmt_pct(p["top10_holder_pct"])}</td>'
            f'<td class="num">{fmt_pct(p["lp_locked_pct"])}</td>'
            f'<td class="num">{fmt_pct(p["buy_tax_pct"])}</td>'
            f'<td class="num">{fmt_pct(p["sell_tax_pct"])}</td>'
            f'<td>{badge(level)} {flag_html}</td></tr>')
    return "".join(rows) or '<tr><td colspan="11" class="empty">no pool checks yet</td></tr>'


def _flow_cards(flows: dict[str, list[dict]]) -> str:
    if not flows:
        return '<div class="empty">no flow series yet (run analyze-flows)</div>'
    cards = []
    for addr, rows in flows.items():
        last = rows[-1]
        total_in = sum(float(r["daily_inflow"] or 0) for r in rows)
        total_out = sum(float(r["daily_outflow"] or 0) for r in rows)
        ratio = total_out / total_in if total_in else None
        level = "high" if ratio and ratio > 1 else ("med" if ratio and ratio > 0.8 else "low")
        search = esc(addr.lower())
        cards.append(
            f'<div class="card" data-row data-risk="{level}" data-search="{search}">'
            f'<h3><code>{esc(addr)}</code> {badge(level)}</h3>'
            f'<div class="stats"><span>days <b>{len(rows)}</b></span>'
            f'<span>inflow <b>{fmt_num(total_in)}</b></span>'
            f'<span>outflow <b>{fmt_num(total_out)}</b></span>'
            f'<span>outflow/inflow <b>{"n/a" if ratio is None else f"{ratio:.2f}"}</b></span>'
            f'<span>latest cumulative net <b>{fmt_num(last["cumulative_net"])}</b></span></div>'
            f'{svg_flow_chart(rows)}</div>')
    return "".join(cards)


def build_html(conn, generated_at: int | None = None) -> str:
    audits = _latest_audits(conn)
    pools = _latest_pools(conn)
    flows = _flows_by_protocol(conn)
    ts = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(generated_at or time.time()))
    levels = ["all", "low", "med", "high"]
    options = "".join(f'<option value="{v}">{v}</option>' for v in levels)
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>DeFi risk report</title>
<style>{CSS}</style></head>
<body>
<header><h1>DeFi risk report</h1>
<div class="sub">generated {ts} &middot; {len(audits)} contracts &middot; {len(pools)} pools &middot; {len(flows)} flow series</div></header>
<div class="controls">
<input id="q" type="search" placeholder="search name, address, chain, mechanism..." aria-label="search">
<select id="risk" aria-label="risk filter">{options}</select>
</div>
<h2>Contract audits</h2>
<table><thead><tr><th>Name</th><th>Address</th><th>Chain</th><th>Verified</th><th>Yield mechanism</th>
<th>Score</th><th>Risk</th><th>Admin privileges</th></tr></thead>
<tbody>{_audit_rows(audits)}</tbody></table>
<h2>Pools and token checks</h2>
<table><thead><tr><th>Token</th><th>Chain</th><th>DEX</th><th>LP (USD)</th><th>Market cap</th>
<th>LP / MCap</th><th>Top-10</th><th>LP locked</th><th>Buy tax</th><th>Sell tax</th><th>Flags</th></tr></thead>
<tbody>{_pool_rows(pools)}</tbody></table>
<h2>Reserve flows</h2>
{_flow_cards(flows)}
<script>{JS}</script>
</body></html>
"""


def build_report(conn, out_path: Path | str) -> Path:
    doc = build_html(conn)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc, encoding="utf-8")
    return out
