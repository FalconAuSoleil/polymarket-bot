"""Chainlink on-chain oracle reader (Polygon).

Polls latestRoundData() via eth_call JSON-RPC. Multiple public RPCs are
rotated on failure. If all RPCs are down, falls back to Binance REST
without resetting the oracle timestamp (so freshness checks stay honest).
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

import aiohttp

from src.utils.logger import setup_logger

log = setup_logger("feeds.chainlink")

RPC_ENDPOINTS = [
    "https://polygon-bor-rpc.publicnode.com",
    "https://1rpc.io/matic",
    "https://polygon.drpc.org",
]
DECIMALS = 8
LATEST_ROUND_SELECTOR = "0xfeaf968c"


class ChainlinkFeed:
    """One asset, one oracle contract."""

    def __init__(
        self,
        symbol: str,
        contract_address: str,
        binance_symbol: str,
        poll_interval: float = 3.0,
    ):
        self.symbol = symbol
        self.contract_address = contract_address
        self.binance_symbol = binance_symbol
        self.poll_interval = poll_interval
        self.last_price: float = 0.0
        self.last_oracle_ts: float = 0.0   # on-chain updatedAt (real freshness)
        self._running = False
        self._session: Optional[aiohttp.ClientSession] = None
        self._rpc_idx = 0

    async def start(self) -> None:
        self._running = True
        self._session = aiohttp.ClientSession()
        log.info("[Chainlink %s] starting (contract=%s..., poll=%.1fs)",
                 self.symbol, self.contract_address[:10], self.poll_interval)
        while self._running:
            try:
                price, updated_at = await self._fetch_chain()
                if price > 0:
                    self.last_price = price
                    self.last_oracle_ts = updated_at or time.time()
                else:
                    fallback = await self._fetch_binance_rest()
                    if fallback > 0:
                        # Keep last_oracle_ts unchanged so age stays honest.
                        self.last_price = fallback
            except Exception as e:
                log.debug("[Chainlink %s] poll error: %s", self.symbol, e)
            await asyncio.sleep(self.poll_interval)

    async def stop(self) -> None:
        self._running = False
        if self._session:
            await self._session.close()
        log.info("[Chainlink %s] stopped", self.symbol)

    @property
    def oracle_age_sec(self) -> float:
        if self.last_oracle_ts <= 0:
            return float("inf")
        return time.time() - self.last_oracle_ts

    async def _fetch_chain(self) -> tuple[float, float]:
        for _ in range(len(RPC_ENDPOINTS)):
            rpc = RPC_ENDPOINTS[self._rpc_idx]
            try:
                price, ts = await self._call(rpc)
                if price > 0:
                    return price, ts
            except Exception as e:
                log.debug("[Chainlink %s] %s failed: %s", self.symbol, rpc, e)
            self._rpc_idx = (self._rpc_idx + 1) % len(RPC_ENDPOINTS)
        return 0.0, 0.0

    async def _call(self, rpc: str) -> tuple[float, float]:
        payload = {
            "jsonrpc": "2.0", "id": 1, "method": "eth_call",
            "params": [
                {"to": self.contract_address, "data": LATEST_ROUND_SELECTOR},
                "latest",
            ],
        }
        async with self._session.post(
            rpc, json=payload, timeout=aiohttp.ClientTimeout(total=5)
        ) as r:
            if r.status != 200:
                return 0.0, 0.0
            j = await r.json()
        hex_data = j.get("result", "")
        if not hex_data or len(hex_data) < 66:
            return 0.0, 0.0
        data = hex_data[2:]
        answer = int(data[64:128], 16)
        if answer >= 2**255:
            answer -= 2**256
        if answer <= 0:
            return 0.0, 0.0
        price = answer / (10 ** DECIMALS)
        updated_at = float(int(data[192:256], 16))
        return price, updated_at

    async def _fetch_binance_rest(self) -> float:
        try:
            async with self._session.get(
                "https://api.binance.com/api/v3/ticker/price",
                params={"symbol": self.binance_symbol},
                timeout=aiohttp.ClientTimeout(total=5),
            ) as r:
                if r.status == 200:
                    return float((await r.json())["price"])
        except (aiohttp.ClientError, TimeoutError, KeyError, ValueError):
            pass
        return 0.0
