"""Per-asset rolling 60-minute Binance price buffer, sampled at 1 Hz.

A background task wakes up every second and snapshots `binance.last_price`
for every tracked asset. Each tick exports the buffer as a list of
[ts, price] pairs over the last 3600 seconds.

This is independent of the strategy tick interval — even if the C++ runs
every 2s, it still receives per-second history on every tick.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Optional

from src.feeds.binance import BinanceFeed
from src.utils.logger import setup_logger

log = setup_logger("feeds.price_history")

WINDOW_SEC = 3600          # 60 minutes
SAMPLE_HZ  = 1.0           # samples per second
MAX_SAMPLES = int(WINDOW_SEC * SAMPLE_HZ) + 8


class PriceHistory:
    """Background sampler keeping a 60-min ring buffer of Binance prices."""

    def __init__(self, feeds: dict[str, BinanceFeed]):
        self._feeds = feeds
        self._buf: dict[str, deque[tuple[float, float]]] = {
            asset: deque(maxlen=MAX_SAMPLES) for asset in feeds
        }
        self._task: Optional[asyncio.Task] = None
        self._running = False

    async def start(self) -> None:
        self._running = True
        self._task = asyncio.create_task(self._loop())
        log.info("[PriceHistory] sampling %s every %.1fs",
                 list(self._feeds.keys()), 1.0 / SAMPLE_HZ)

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()

    async def _loop(self) -> None:
        period = 1.0 / SAMPLE_HZ
        try:
            while self._running:
                now = time.time()
                cutoff = now - WINDOW_SEC
                for asset, feed in self._feeds.items():
                    p = feed.last_price
                    if p > 0:
                        buf = self._buf[asset]
                        buf.append((now, p))
                        # Trim by timestamp (deque maxlen handles overflow,
                        # this also drops anything older than 60 min).
                        while buf and buf[0][0] < cutoff:
                            buf.popleft()
                await asyncio.sleep(period)
        except asyncio.CancelledError:
            pass

    def export(self, asset: str) -> list[list[float]]:
        """Return list of [ts, price] over the last 60 min for an asset."""
        buf = self._buf.get(asset)
        if not buf:
            return []
        # Round ts/price to keep payload compact; full precision unnecessary
        # for chart-style indicators.
        return [[round(ts, 3), round(p, 6)] for ts, p in buf]
