"""Polymarket Up/Down market discovery + orderbook polling.

Markets are discovered by deterministic slug:
    {asset_prefix}-updown-{label}-{aligned_unix_ts}
where label is "5m" or "15m" and aligned_unix_ts = floor(now / interval) * interval.

Reference price ("price to beat") is fetched from the past-results API.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

import aiohttp

from src.utils.logger import setup_logger

log = setup_logger("feeds.polymarket")

INTERVAL_5M = 300
INTERVAL_15M = 900

VARIANT_BY_DURATION = {INTERVAL_5M: "fiveminute", INTERVAL_15M: "fifteen"}


@dataclass
class MarketInfo:
    condition_id: str = ""
    asset: str = ""
    interval_sec: int = 300
    question: str = ""
    slug: str = ""
    token_id_up: str = ""
    token_id_down: str = ""
    reference_price: float = 0.0
    start_time: float = 0.0
    end_time: float = 0.0
    accepting_orders: bool = False

    @property
    def time_remaining(self) -> float:
        return max(0.0, self.end_time - time.time())

    @property
    def is_expired(self) -> bool:
        return time.time() >= self.end_time


@dataclass
class OrderbookState:
    timestamp: float = 0.0
    best_bid_up: float = 0.0
    best_ask_up: float = 0.0
    best_bid_down: float = 0.0
    best_ask_down: float = 0.0
    depth_bid_up: float = 0.0
    depth_ask_up: float = 0.0
    depth_bid_down: float = 0.0
    depth_ask_down: float = 0.0
    mid_up: float = 0.5
    spread_up: float = 1.0
    spread_down: float = 1.0
    tick_size: float = 0.01
    neg_risk: bool = False


def compute_slug(asset_prefix: str, interval_sec: int, ts: Optional[float] = None) -> str:
    if ts is None or ts <= 0:
        ts = time.time()
    aligned = int(ts // interval_sec) * interval_sec
    label = "5m" if interval_sec == INTERVAL_5M else "15m"
    return f"{asset_prefix}-updown-{label}-{aligned}"


class PolymarketFeed:
    """Discovers active Up/Down markets and polls orderbooks for those
    approaching their close."""

    def __init__(
        self,
        asset_intervals: dict[str, tuple[int, ...]],
        asset_prefix_map: dict[str, str],
        gamma_url: str = "https://gamma-api.polymarket.com",
        clob_url: str = "https://clob.polymarket.com",
    ):
        self._asset_intervals = asset_intervals       # asset -> (intervals,)
        self._prefix = asset_prefix_map                # asset -> slug prefix
        self.gamma_url = gamma_url
        self.clob_url = clob_url
        self.markets: dict[str, MarketInfo] = {}       # condition_id -> info
        self.orderbooks: dict[str, OrderbookState] = {}
        self._session: Optional[aiohttp.ClientSession] = None
        self._running = False

    async def start(self) -> None:
        self._running = True
        self._session = aiohttp.ClientSession()
        log.info("[Polymarket] starting; assets=%s",
                 list(self._asset_intervals.keys()))
        await asyncio.gather(
            self._discovery_loop(),
            self._lifecycle_loop(),
            self._orderbook_loop(),
        )

    async def stop(self) -> None:
        self._running = False
        if self._session:
            await self._session.close()
        log.info("[Polymarket] stopped")

    async def _discovery_loop(self) -> None:
        while self._running:
            try:
                await self._discover()
            except Exception as e:
                log.error("[Polymarket] discover error: %s", e)
            await asyncio.sleep(3)

    async def _lifecycle_loop(self) -> None:
        while self._running:
            now = time.time()
            for cid, m in list(self.markets.items()):
                if m.is_expired:
                    log.info("[Polymarket] expired: %s", m.slug)
                    self.markets.pop(cid, None)
                    self.orderbooks.pop(cid, None)
                    continue
                if m.reference_price <= 0 and now >= m.start_time:
                    rp = await self._fetch_reference_price(
                        m.slug, m.start_time, m.interval_sec
                    )
                    if rp > 0:
                        m.reference_price = rp
                        log.info("[Polymarket] ref price for %s: $%.4f",
                                 m.slug, rp)
                if not m.accepting_orders and now >= m.start_time - 5:
                    m.accepting_orders = True
            await asyncio.sleep(1)

    async def _orderbook_loop(self) -> None:
        while self._running:
            for cid, m in list(self.markets.items()):
                if m.is_expired or not m.accepting_orders:
                    continue
                # Only poll books once we're within a reasonable window
                window = 900 if m.interval_sec > 300 else 420
                if m.time_remaining > window:
                    continue
                try:
                    await self._fetch_orderbook(cid, m)
                except Exception as e:
                    log.debug("[Polymarket] OB error: %s", e)
            await asyncio.sleep(2)

    async def _discover(self) -> None:
        now = time.time()
        for asset, intervals in self._asset_intervals.items():
            prefix = self._prefix.get(asset, asset.lower())
            for interval in intervals:
                aligned = int(now // interval) * interval
                # Look at current and next two windows
                for offset in range(3):
                    slug = compute_slug(prefix, interval, aligned + offset * interval)
                    if any(m.slug == slug for m in self.markets.values()):
                        continue
                    info = await self._fetch_market(slug, asset, interval)
                    if info and not info.is_expired:
                        self.markets[info.condition_id] = info
                        log.info(
                            "[Polymarket] discovered: %s | T-%ds",
                            slug, int(info.time_remaining),
                        )

    async def _fetch_market(
        self, slug: str, asset: str, interval: int
    ) -> Optional[MarketInfo]:
        try:
            async with self._session.get(
                f"{self.gamma_url}/events",
                params={"slug": slug},
                timeout=aiohttp.ClientTimeout(total=8),
            ) as r:
                if r.status != 200:
                    return None
                events = await r.json()
            if not events:
                return None
            event = events[0]
            markets = event.get("markets", [])
            if not markets:
                return None
            mk = markets[0]
            cid = mk.get("conditionId", "")
            if not cid:
                return None
            tokens = mk.get("clobTokenIds", "")
            try:
                if isinstance(tokens, str) and tokens:
                    tokens = json.loads(tokens)
                if not isinstance(tokens, list):
                    tokens = []
            except (json.JSONDecodeError, ValueError):
                tokens = []
            up = tokens[0] if len(tokens) > 0 else ""
            down = tokens[1] if len(tokens) > 1 else ""

            end_ts = self._iso_to_epoch(mk.get("endDate", ""))
            start_ts = self._iso_to_epoch(mk.get("eventStartTime", ""))
            if end_ts <= 0 or start_ts <= 0:
                # Fall back to slug timestamp
                try:
                    slug_ts = int(slug.rsplit("-", 1)[-1])
                    start_ts = float(slug_ts)
                    end_ts = float(slug_ts + interval)
                except (ValueError, IndexError):
                    pass

            ref = 0.0
            if start_ts > 0 and time.time() >= start_ts:
                ref = await self._fetch_reference_price(slug, start_ts, interval)

            return MarketInfo(
                condition_id=cid,
                asset=asset,
                interval_sec=interval,
                question=mk.get("question", ""),
                slug=slug,
                token_id_up=up,
                token_id_down=down,
                reference_price=ref,
                start_time=start_ts,
                end_time=end_ts,
                accepting_orders=bool(mk.get("acceptingOrders", False)),
            )
        except (aiohttp.ClientError, json.JSONDecodeError) as e:
            log.debug("[Polymarket] fetch_market %s: %s", slug, e)
            return None

    async def _fetch_orderbook(self, cid: str, m: MarketInfo) -> None:
        ob = self.orderbooks.setdefault(cid, OrderbookState())
        ob.timestamp = time.time()
        for side, token_id in (("up", m.token_id_up), ("down", m.token_id_down)):
            if not token_id:
                continue
            try:
                async with self._session.get(
                    f"{self.clob_url}/book",
                    params={"token_id": token_id},
                    timeout=aiohttp.ClientTimeout(total=5),
                ) as r:
                    if r.status != 200:
                        continue
                    book = await r.json()
            except (aiohttp.ClientError, TimeoutError):
                continue

            bids = sorted(book.get("bids", []),
                          key=lambda x: -float(x.get("price", 0)))
            asks = sorted(book.get("asks", []),
                          key=lambda x: float(x.get("price", 0)))
            best_bid = float(bids[0]["price"]) if bids else 0.0
            best_ask = float(asks[0]["price"]) if asks else 0.0
            depth_bid = sum(
                float(b.get("size", 0)) * float(b.get("price", 0))
                for b in bids[:10]
            )
            depth_ask = sum(
                float(a.get("size", 0)) * float(a.get("price", 0))
                for a in asks[:10]
            )
            try:
                ob.tick_size = float(book.get("tick_size", 0.01) or 0.01)
            except (TypeError, ValueError):
                pass
            ob.neg_risk = bool(book.get("neg_risk", False))

            if side == "up":
                ob.best_bid_up = best_bid
                ob.best_ask_up = best_ask
                ob.depth_bid_up = depth_bid
                ob.depth_ask_up = depth_ask
                if best_bid and best_ask:
                    ob.mid_up = (best_bid + best_ask) / 2
                    ob.spread_up = best_ask - best_bid
            else:
                ob.best_bid_down = best_bid
                ob.best_ask_down = best_ask
                ob.depth_bid_down = depth_bid
                ob.depth_ask_down = depth_ask
                if best_bid and best_ask:
                    ob.spread_down = best_ask - best_bid

    async def _fetch_reference_price(
        self, slug: str, start_time: float, duration: int
    ) -> float:
        parts = slug.split("-")
        symbol = parts[0].upper() if parts else "BTC"
        variant = VARIANT_BY_DURATION.get(duration, "fiveminute")
        start_iso = datetime.fromtimestamp(
            start_time, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        try:
            async with self._session.get(
                "https://polymarket.com/api/past-results",
                params={
                    "symbol": symbol,
                    "variant": variant,
                    "assetType": "crypto",
                    "currentEventStartTime": start_iso,
                },
                headers={"User-Agent": "Mozilla/5.0",
                         "Accept": "application/json"},
                timeout=aiohttp.ClientTimeout(total=8),
            ) as r:
                if r.status != 200:
                    return 0.0
                data = await r.json()
            if data.get("status") != "success":
                return 0.0
            results = data.get("data", {}).get("results", [])
            if not results:
                return 0.0
            return float(results[-1]["closePrice"])
        except (aiohttp.ClientError, TimeoutError, KeyError, ValueError, IndexError):
            return 0.0

    async def fetch_outcome(
        self, slug: str, start_time: float, duration: int
    ) -> Optional[str]:
        """Return 'up' / 'down' once Polymarket has resolved the market."""
        parts = slug.split("-")
        symbol = parts[0].upper() if parts else "BTC"
        variant = VARIANT_BY_DURATION.get(duration, "fiveminute")
        next_start = start_time + duration
        next_iso = datetime.fromtimestamp(
            next_start, tz=timezone.utc
        ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
        try:
            async with self._session.get(
                "https://polymarket.com/api/past-results",
                params={
                    "symbol": symbol,
                    "variant": variant,
                    "assetType": "crypto",
                    "currentEventStartTime": next_iso,
                },
                headers={"User-Agent": "Mozilla/5.0",
                         "Accept": "application/json"},
                timeout=aiohttp.ClientTimeout(total=8),
            ) as r:
                if r.status != 200:
                    return None
                data = await r.json()
            if data.get("status") != "success":
                return None
            results = data.get("data", {}).get("results", [])
            if not results:
                return None
            expected = datetime.fromtimestamp(
                start_time, tz=timezone.utc
            ).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            last = results[-1]
            if last.get("startTime") != expected:
                return None
            outcome = last.get("outcome", "").lower()
            return outcome if outcome in ("up", "down") else None
        except (aiohttp.ClientError, TimeoutError, KeyError, ValueError, IndexError):
            return None

    @staticmethod
    def _iso_to_epoch(s: str) -> float:
        if not s:
            return 0.0
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
