from defi_risk import feed

EVM = "0x" + "a" * 40


def _feeds():
    return [{"chainId": "bsc", "tokenAddress": EVM},
            {"chainId": "solana", "tokenAddress": "So1111111111111111111111111111111111111111"}], []


def _run(history, prices, now, **kw):
    pair = lambda t, c: {"pair_address": "0xp", "dex": "pancake", "lp_usd": prices[c][1],
                         "price_usd": prices[c][0], "market_cap_usd": 1e6,
                         "pair_created_at": (now - 3600) * 1000}
    return feed.run_feed(["bsc", "sol"], 10, 1000, history, feeds_fn=_feeds, pair_fn=pair,
                         goplus_fn=lambda t, c: {"hidden_owner": "1", "dex": []},
                         rugcheck_fn=lambda m: {"risks": []}, mint_fn=lambda m: None,
                         now=now, sleeper=lambda s: None, **kw)


def test_first_run_scores_and_records_history():
    h = {}
    out = _run(h, {"bsc": (1.0, 50000), "sol": (2.0, 20000)}, 1000)
    assert len(out) == 2 and len(h) == 2
    bsc = next(r for r in out if r["chain"] == "bsc")
    assert bsc["riskScore"] == 25 and bsc["riskLevel"] == "medium"
    assert bsc["outcome"] is None and bsc["ageHours"] == 1.0
    assert bsc["summary"].startswith("MEDIUM 25/100: hidden owner")


def test_later_run_reports_outcome_for_tracked_tokens():
    h = {}
    _run(h, {"bsc": (1.0, 50000), "sol": (2.0, 20000)}, 1000)
    out = _run(h, {"bsc": (0.9, 1000), "sol": (2.2, 20000)}, 5000, max_tracked=10)
    by = {r["chain"]: r for r in out}
    assert by["bsc"]["outcome"] == "liquidity_removed" and by["bsc"]["lpRetentionPct"] == 2.0
    assert by["sol"]["outcome"] == "ok" and by["sol"]["priceChangeSinceFirstSeenPct"] == 10.0


def test_low_liquidity_skipped_and_trim():
    h = {}
    out = _run(h, {"bsc": (1.0, 10), "sol": (2.0, 10)}, 1000)
    assert out == [] and h == {}
    big = {f"bsc:{i}": {"firstSeenAt": i} for i in range(5)}
    assert set(feed.trim_history(big, 2)) == {"bsc:4", "bsc:3"}
