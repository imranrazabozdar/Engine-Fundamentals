"""Thin client for the public Hyperliquid info API and leaderboard.

All functions return plain Python objects parsed from JSON. Pagination
helpers yield pages so callers can persist progress incrementally.
"""
from __future__ import annotations

import time
from typing import Iterator

import requests

from . import config


class HyperliquidClient:
    def __init__(self, info_url: str = config.INFO_URL,
                 min_interval: float = config.REQUEST_INTERVAL,
                 session: requests.Session | None = None):
        self.info_url = info_url
        self.min_interval = min_interval
        self.session = session or requests.Session()
        self._last_call = 0.0

    # ------------------------------------------------------------------ core
    def post_info(self, payload: dict, retries: int = 10):
        """POST to /info with throttling and exponential-backoff retries.

        Rate-limit (429) responses back off much longer than other errors.
        """
        for attempt in range(retries):
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)
            try:
                resp = self.session.post(self.info_url, json=payload, timeout=30)
                self._last_call = time.monotonic()
                if resp.status_code == 429:
                    if attempt == retries - 1:
                        resp.raise_for_status()
                    time.sleep(min(60, 5 * 2 ** attempt))
                    continue
                if resp.status_code >= 500:
                    raise requests.HTTPError(f"HTTP {resp.status_code}")
                resp.raise_for_status()
                return resp.json()
            except (requests.RequestException, ValueError):
                if attempt == retries - 1:
                    raise
                time.sleep(2 ** attempt)

    # ------------------------------------------------------------ leaderboard
    def leaderboard(self) -> list[dict]:
        """Full public leaderboard (all rows, sorted by the API)."""
        resp = self.session.get(config.LEADERBOARD_URL, timeout=120)
        resp.raise_for_status()
        return resp.json()["leaderboardRows"]

    # ---------------------------------------------------------------- market
    def meta_and_asset_ctxs(self) -> tuple[dict, list[dict]]:
        """Universe metadata plus live asset contexts (incl. open interest)."""
        meta, ctxs = self.post_info({"type": "metaAndAssetCtxs"})
        return meta, ctxs

    def candles(self, coin: str, interval: str, start_ms: int, end_ms: int) -> list[dict]:
        payload = {"type": "candleSnapshot",
                   "req": {"coin": coin, "interval": interval,
                           "startTime": start_ms, "endTime": end_ms}}
        return self.post_info(payload) or []

    def funding_history(self, coin: str, start_ms: int, end_ms: int) -> list[dict]:
        payload = {"type": "fundingHistory", "coin": coin,
                   "startTime": start_ms, "endTime": end_ms}
        return self.post_info(payload) or []

    # ----------------------------------------------------------------- wallets
    def user_fills_page(self, user: str, start_ms: int, end_ms: int | None = None) -> list[dict]:
        payload = {"type": "userFillsByTime", "user": user,
                   "startTime": start_ms, "aggregateByTime": False}
        if end_ms is not None:
            payload["endTime"] = end_ms
        return self.post_info(payload) or []

    def iter_user_fills(self, user: str, start_ms: int,
                        max_pages: int = config.MAX_FILL_PAGES) -> Iterator[list[dict]]:
        """Yield fill pages from start_ms forward until the API runs dry."""
        cursor = start_ms
        for _ in range(max_pages):
            page = self.user_fills_page(user, cursor)
            if not page:
                return
            yield page
            if len(page) < config.FILLS_PAGE_LIMIT:
                return
            cursor = max(f["time"] for f in page) + 1


def iter_user_funding(client: HyperliquidClient, user: str, start_ms: int,
                      max_pages: int = config.MAX_FUNDING_PAGES) -> Iterator[list[dict]]:
    """Funding payments received/paid by a wallet, paged forward by time."""
    cursor = start_ms
    for _ in range(max_pages):
        page = client.post_info({"type": "userFunding", "user": user,
                                 "startTime": cursor}) or []
        if not page:
            return
        yield page
        cursor = max(r["time"] for r in page) + 1


def iter_paginated_candles(client: HyperliquidClient, coin: str, interval: str,
                           start_ms: int, end_ms: int) -> Iterator[list[dict]]:
    """Walk forward through candleSnapshot pages (the API caps page size)."""
    cursor = start_ms
    while cursor < end_ms:
        page = client.candles(coin, interval, cursor, end_ms)
        if not page:
            return
        yield page
        last_t = max(c["t"] for c in page)
        if last_t <= cursor:
            return
        cursor = last_t + 1


def iter_paginated_funding(client: HyperliquidClient, coin: str,
                           start_ms: int, end_ms: int) -> Iterator[list[dict]]:
    cursor = start_ms
    while cursor < end_ms:
        page = client.funding_history(coin, cursor, end_ms)
        if not page:
            return
        yield page
        last_t = max(r["time"] for r in page)
        if last_t <= cursor:
            return
        cursor = last_t + 1
