"""Apify Actor: newest token pairs with a risk score and a tracked outcome."""
import asyncio

from apify import Actor

from defi_risk import feed

HISTORY_STORE = "new-pairs-risk-feed-history"
HISTORY_KEY = "history"
VALID_CHAINS = set(feed.FEED_CHAINS)


async def run() -> None:
    inp = await Actor.get_input() or {}
    chains = [c for c in (inp.get("chains") or list(feed.FEED_CHAINS)) if c in VALID_CHAINS]
    if not chains:
        await Actor.fail(status_message="chains must include at least one of eth, bsc, base, sol")
        return
    store = await Actor.open_key_value_store(name=HISTORY_STORE)
    history = await store.get_value(HISTORY_KEY) or {}
    records = await asyncio.to_thread(
        feed.run_feed, chains,
        int(inp.get("maxTokens", 10)), float(inp.get("minLiquidityUsd", 5000)),
        history, int(inp.get("maxTrackedTokens", 10)))
    await store.set_value(HISTORY_KEY, feed.trim_history(history))
    if records:
        await Actor.push_data(records)
    Actor.log.info("scored %d pair(s); %d token(s) in history", len(records), len(history))


async def main() -> None:
    async with Actor:
        await run()


if __name__ == "__main__":
    asyncio.run(main())
