"""Binance trade-stream WebSocket feed (spot)."""

from __future__ import annotations

import asyncio
import json
from typing import Optional

import websockets
from websockets.exceptions import ConnectionClosed

from src.utils.logger import setup_logger

log = setup_logger("feeds.binance")


class BinanceFeed:
    """Streams real-time trades for one asset.

    Public state:
        last_price (float), last_timestamp (epoch seconds).
    """

    def __init__(self, symbol: str, url: str):
        self.symbol = symbol
        self.url = url
        self.last_price: float = 0.0
        self.last_timestamp: float = 0.0
        self._running = False
        self._ws = None

    async def start(self) -> None:
        self._running = True
        backoff = 2.0
        while self._running:
            try:
                log.info("[Binance %s] connecting to %s", self.symbol, self.url)
                async with websockets.connect(
                    self.url, ping_interval=20, ping_timeout=10
                ) as ws:
                    self._ws = ws
                    backoff = 2.0
                    log.info("[Binance %s] connected", self.symbol)
                    async for msg in ws:
                        if not self._running:
                            break
                        self._handle(msg)
            except (ConnectionClosed, OSError) as e:
                if self._running:
                    log.warning("[Binance %s] disconnect (%s) — retry in %.0fs",
                                self.symbol, e, backoff)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 60.0)
            except Exception as e:
                log.error("[Binance %s] unexpected: %s", self.symbol, e)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 1.5, 60.0)

    def _handle(self, raw: str) -> None:
        try:
            data = json.loads(raw)
            self.last_price = float(data["p"])
            self.last_timestamp = data["T"] / 1000.0
        except (KeyError, ValueError, TypeError):
            pass

    async def stop(self) -> None:
        self._running = False
        if self._ws:
            await self._ws.close()
        log.info("[Binance %s] stopped", self.symbol)
