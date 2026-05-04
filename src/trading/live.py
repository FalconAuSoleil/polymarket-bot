"""Live trader skeleton — wires py-clob-client to place real FAK orders.

Kept intentionally minimal: init client, place buy, place sell.
Resolution flow is identical to paper (uses fetch_outcome + binary close
of the Position). The real fill price is read back from py-clob-client's
order response.

NOT YET IMPLEMENTED FULLY: this file gives you the structure and a working
init path; the buy/sell methods raise NotImplementedError so paper mode is
the safe default. Fill in `_place_market_order` when you're ready to push
real money — the contract and types are all in place.
"""

from __future__ import annotations

import asyncio
import time
from typing import Optional

from src.config import PolymarketConfig
from src.feeds.polymarket import MarketInfo, OrderbookState
from src.strategy.protocol import BuyDecision, SellDecision
from src.trading.portfolio import Portfolio
from src.utils.db import Database
from src.utils.logger import setup_logger

log = setup_logger("trading.live")

try:
    from py_clob_client.client import ClobClient
    from py_clob_client.constants import POLYGON
    _HAS_CLOB = True
except ImportError:
    _HAS_CLOB = False


class LiveTrader:
    """Stub: paper-mode equivalent that would route orders through CLOB."""

    def __init__(self, portfolio: Portfolio, db: Database, cfg: PolymarketConfig):
        self.portfolio = portfolio
        self.db = db
        self.cfg = cfg
        self._client = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._pending: dict[int, dict] = {}

    async def start(self) -> None:
        if not _HAS_CLOB:
            raise RuntimeError(
                "py-clob-client not installed — pip install py-clob-client>=0.6"
            )
        if not self.cfg.private_key:
            raise RuntimeError("POLYMARKET_PRIVATE_KEY missing in .env")
        self._loop = asyncio.get_event_loop()

        def _init():
            kwargs = dict(
                host="https://clob.polymarket.com",
                chain_id=POLYGON,
                key=self.cfg.private_key,
                signature_type=self.cfg.signature_type,
            )
            if self.cfg.signature_type != 0 and self.cfg.funder:
                kwargs["funder"] = self.cfg.funder
            client = ClobClient(**kwargs)
            client.set_api_creds(client.create_or_derive_api_creds())
            return client

        self._client = await self._loop.run_in_executor(None, _init)
        log.info("[Live] CLOB client ready (wallet=%s)",
                 self.cfg.wallet_address[:10] + "...")

    async def restore_pending(self) -> None:
        rows = await self.db.get_pending(mode="live")
        if rows:
            log.info("[Live] %d pending trade(s) — fill restore in your impl", len(rows))

    async def execute_buy(
        self, decision: BuyDecision, market: MarketInfo, ob: OrderbookState
    ) -> Optional[int]:
        raise NotImplementedError(
            "Live BUY: implement order signing via py-clob-client. "
            "See py_clob_client.client.ClobClient.create_order / post_order."
        )

    async def execute_sell(
        self, decision: SellDecision, ob: Optional[OrderbookState]
    ) -> Optional[float]:
        raise NotImplementedError("Live SELL: same plumbing as BUY but SIDE=SELL.")

    async def check_resolutions(self, fetch_outcome) -> list[dict]:
        return []

    @property
    def pending_count(self) -> int:
        return len(self._pending)
