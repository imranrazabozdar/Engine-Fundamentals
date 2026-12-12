"""Forward shadow tracker.

snapshot()  records one 'entry' observation per qualifying pool that has none yet:
            price, LP, market cap, and GoPlus tax and honeypot state.
followup()  re-checks every tracked token and records a 'followup' observation with:
            price change %, LP retention %, and whether tax or honeypot status changed.

Fetchers are injectable so the logic can be tested offline. The defaults use DexScreener
and GoPlus through launch_scanner (paced, with one retry on HTTP 429).
"""
from __future__ import annotations

import sqlite3

from . import db, launch_scanner as ls

TAX_CHANGE_PP = 1.0  # a change of more than one percentage point counts as a tax change
LOW_LP_PCT = 20.0              # LP retention below this is a severe drop
PRICE_ONLY_SHARE = 0.6         # LP kept within 60% of the price-only expectation = price collapse


def expected_lp_pct(price_change_pct: float | None) -> float | None:
    """LP value retained (%) if only the price moved and nobody added or removed liquidity.

    In a constant-product pool, the USD value of liquidity scales with the square root of the
    token price. Concentrated-liquidity pools only approximate this.
    """
    if price_change_pct is None:
        return None
    return 100.0 * max(0.0, 1.0 + price_change_pct / 100.0) ** 0.5


LOCKED_LP_PCT = 95.0


def outcome_label(price_change_pct: float | None, lp_retention_pct: float | None,
                  honeypot_changed: int | None = None,
                  lp_locked_pct: float | None = None) -> str | None:
    """Classify a tracked pool's latest state.

    honeypot            a honeypot flip was recorded
    liquidity_removed   LP fell below LOW_LP_PCT and well below what the price fall explains
    price_collapse      LP fell below LOW_LP_PCT in line with the price fall (holders sold)
    severe_drop         LP fell below LOW_LP_PCT but the price change is unknown
    ok                  LP at or above LOW_LP_PCT
    None                no followup yet

    When at least LOCKED_LP_PCT of the LP is locked or burned, the deployer cannot
    pull it, so a low retention is labelled price_collapse.
    """
    if honeypot_changed == 1:
        return "honeypot"
    if lp_retention_pct is None:
        return None
    if lp_retention_pct >= LOW_LP_PCT:
        return "ok"
    if lp_locked_pct is not None and lp_locked_pct >= LOCKED_LP_PCT:
        return "price_collapse"
    expected = expected_lp_pct(price_change_pct)
    if expected is None:
        return "severe_drop"
    return "price_collapse" if lp_retention_pct >= PRICE_ONLY_SHARE * expected \
        else "liquidity_removed"


def default_market(token: str, chain: str) -> dict | None:
    pair = ls.fetch_dexscreener(token, chain)
    if not pair:
        return None
    return {"price_usd": pair.get("price_usd"), "lp_usd": pair.get("lp_usd"),
            "market_cap_usd": pair.get("market_cap_usd")}


def default_security(token: str, chain: str) -> dict | None:
    """GoPlus state, or None when unavailable (rate limited, error, or no record)."""
    try:
        return ls.goplus_security(token, chain)
    except (ls.RateLimited, RuntimeError, ValueError, OSError):
        return None


def _latest_pools(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT p.* FROM pool_metrics p JOIN ("
        " SELECT token_address, chain, MAX(checked_at) AS mx FROM pool_metrics"
        " GROUP BY token_address, chain) m "
        "ON p.token_address=m.token_address AND p.chain=m.chain AND p.checked_at=m.mx").fetchall()
    return [dict(r) for r in rows]


def _entry_rows(conn):
    return conn.execute(
        "SELECT * FROM shadow_observations WHERE kind='entry' ORDER BY id").fetchall()


def _latest_observation(conn, token: str, chain: str, entry_id: int):
    return conn.execute(
        "SELECT * FROM shadow_observations WHERE ref_id=? OR id=? ORDER BY id DESC LIMIT 1",
        (entry_id, entry_id)).fetchone()


def snapshot(conn, market=default_market, security=default_security, now: int | None = None) -> list[dict]:
    """Insert an entry observation for each qualifying pool without one. Returns new rows."""
    now = now or db.now()
    tracked = {(r["token_address"], r["chain"]) for r in _entry_rows(conn)}
    added = []
    for pool in _latest_pools(conn):
        key = (pool["token_address"], pool["chain"])
        if key in tracked:
            continue
        if ls.reject_code(pool) is not None:
            continue  # not a qualifying pool under the discovery rules
        m = market(pool["token_address"], pool["chain"]) or {}
        sec = security(pool["token_address"], pool["chain"]) or {}
        cur = conn.execute(
            "INSERT INTO shadow_observations (token_address, chain, kind, observed_at, price_usd,"
            " lp_usd, market_cap_usd, is_honeypot, buy_tax_pct, sell_tax_pct, is_mintable, is_proxy)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (pool["token_address"], pool["chain"], "entry", now, m.get("price_usd"),
             m.get("lp_usd", pool.get("lp_usd")), m.get("market_cap_usd", pool.get("market_cap_usd")),
             sec.get("is_honeypot"), sec.get("buy_tax_pct"), sec.get("sell_tax_pct"),
             sec.get("is_mintable"), sec.get("is_proxy")))
        conn.commit()
        added.append({"id": cur.lastrowid, "token_address": pool["token_address"],
                      "chain": pool["chain"], "price_usd": m.get("price_usd")})
        tracked.add(key)
    return added


def _pct(a, b):
    if a is None or b in (None, 0):
        return None
    return (a / b - 1) * 100


def followup(conn, market=default_market, security=default_security, now: int | None = None) -> list[dict]:
    """Record a followup observation against each entry. Returns the new rows' summaries."""
    now = now or db.now()
    out = []
    for e in _entry_rows(conn):
        m = market(e["token_address"], e["chain"]) or {}
        sec = security(e["token_address"], e["chain"]) or {}
        price_chg = _pct(m.get("price_usd"), e["price_usd"])
        lp_ret = None
        if m.get("lp_usd") is not None and e["lp_usd"]:
            lp_ret = m["lp_usd"] / e["lp_usd"] * 100
        tax_changed = None
        if sec.get("sell_tax_pct") is not None and e["sell_tax_pct"] is not None:
            tax_changed = int(abs(sec["sell_tax_pct"] - e["sell_tax_pct"]) > TAX_CHANGE_PP)
        hp_changed = None
        if sec.get("is_honeypot") is not None and e["is_honeypot"] is not None:
            hp_changed = int(sec["is_honeypot"] == 1 and e["is_honeypot"] != 1)
        cur = conn.execute(
            "INSERT INTO shadow_observations (token_address, chain, kind, ref_id, observed_at,"
            " price_usd, lp_usd, market_cap_usd, is_honeypot, buy_tax_pct, sell_tax_pct,"
            " is_mintable, is_proxy, price_change_pct, lp_retention_pct, tax_changed,"
            " honeypot_changed) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (e["token_address"], e["chain"], "followup", e["id"], now, m.get("price_usd"),
             m.get("lp_usd"), m.get("market_cap_usd"), sec.get("is_honeypot"),
             sec.get("buy_tax_pct"), sec.get("sell_tax_pct"), sec.get("is_mintable"),
             sec.get("is_proxy"), price_chg, lp_ret, tax_changed, hp_changed))
        conn.commit()
        out.append({"entry_id": e["id"], "token_address": e["token_address"], "chain": e["chain"],
                    "price_change_pct": price_chg, "lp_retention_pct": lp_ret,
                    "tax_changed": tax_changed, "honeypot_changed": hp_changed,
                    "followup_id": cur.lastrowid})
    return out


def lp_locked(conn, token: str, chain: str) -> float | None:
    """Latest recorded LP-locked share for a token, if any."""
    try:
        row = conn.execute(
            "SELECT lp_locked_pct FROM pool_metrics WHERE token_address=? AND chain=? "
            "AND lp_locked_pct IS NOT NULL ORDER BY checked_at DESC LIMIT 1",
            (token, chain)).fetchone()
    except sqlite3.OperationalError:
        return None
    return None if row is None else row[0]


def summary(conn) -> list[dict]:
    """Latest followup per tracked token (or the entry itself if none yet)."""
    out = []
    for e in _entry_rows(conn):
        last = conn.execute(
            "SELECT * FROM shadow_observations WHERE kind='followup' AND ref_id=? "
            "ORDER BY id DESC LIMIT 1", (e["id"],)).fetchone()
        out.append({"token_address": e["token_address"], "chain": e["chain"],
                    "entry_observed_at": e["observed_at"], "entry_price_usd": e["price_usd"],
                    "entry_lp_usd": e["lp_usd"],
                    "last_observed_at": (last or e)["observed_at"],
                    "price_change_pct": None if last is None else last["price_change_pct"],
                    "lp_retention_pct": None if last is None else last["lp_retention_pct"],
                    "tax_changed": None if last is None else last["tax_changed"],
                    "honeypot_changed": None if last is None else last["honeypot_changed"],
                    "outcome": None if last is None else outcome_label(
                        last["price_change_pct"], last["lp_retention_pct"],
                        last["honeypot_changed"],
                        lp_locked(conn, e["token_address"], e["chain"])),
                    "followups": conn.execute(
                        "SELECT COUNT(*) FROM shadow_observations WHERE kind='followup' AND ref_id=?",
                        (e["id"],)).fetchone()[0]})
    return out


def summary_metrics(conn: sqlite3.Connection, active_lp_pct: float = 50.0,
                    rug_lp_pct: float = 20.0) -> dict:
    """Forward efficacy metrics over all tracked pools.

    Definitions (per tracked pool, using its latest followup):
      active      LP retention >= active_lp_pct (default 50%)
      rugged      LP retention < rug_lp_pct (default 20%) or a honeypot flip
      return      price change % since entry
      flip        any followup recorded a honeypot or tax flip
    Percentages use followed pools as the denominator. Pools with no followup are pending.
    """
    entries = _entry_rows(conn)
    latest = []
    flip_pools = 0
    for e in entries:
        last = conn.execute(
            "SELECT * FROM shadow_observations WHERE kind='followup' AND ref_id=? "
            "ORDER BY id DESC LIMIT 1", (e["id"],)).fetchone()
        any_flip = conn.execute(
            "SELECT COUNT(*) FROM shadow_observations WHERE kind='followup' AND ref_id=?"
            " AND (honeypot_changed=1 OR tax_changed=1)", (e["id"],)).fetchone()[0]
        flip_pools += 1 if any_flip else 0
        if last is not None:
            latest.append({**dict(last), "lp_locked": lp_locked(conn, e["token_address"], e["chain"])})
    followed = len(latest)
    rets = [r["price_change_pct"] for r in latest if r["price_change_pct"] is not None]
    active = [r for r in latest if r["lp_retention_pct"] is not None
              and r["lp_retention_pct"] >= active_lp_pct]
    rugged = [r for r in latest if (r["lp_retention_pct"] is not None
                                    and r["lp_retention_pct"] < rug_lp_pct)
              or r["honeypot_changed"] == 1]

    def pct(n):
        return None if followed == 0 else n / followed * 100

    return {
        "tracked_pools": len(entries),
        "followed_pools": followed,
        "pending_pools": len(entries) - followed,
        "active_pct": pct(len(active)),
        "rugged_pct": pct(len(rugged)),
        "liquidity_removed_pct": pct(sum(1 for r in latest if outcome_label(
            r["price_change_pct"], r["lp_retention_pct"], r["honeypot_changed"],
            r["lp_locked"]) in ("liquidity_removed", "honeypot", "severe_drop"))),
        "price_collapse_pct": pct(sum(1 for r in latest if outcome_label(
            r["price_change_pct"], r["lp_retention_pct"], r["honeypot_changed"],
            r["lp_locked"]) == "price_collapse")),
        "median_return_pct": _median(rets),
        "mean_return_pct": (sum(rets) / len(rets)) if rets else None,
        "return_samples": len(rets),
        "flip_pools": flip_pools,
    }


def _median(xs: list[float]) -> float | None:
    if not xs:
        return None
    ys = sorted(xs)
    n = len(ys)
    mid = n // 2
    return ys[mid] if n % 2 else (ys[mid - 1] + ys[mid]) / 2
