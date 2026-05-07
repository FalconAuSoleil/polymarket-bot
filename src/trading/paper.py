"""Paper trader: executes decisions against the live orderbook snapshot
without placing any real order."""

from __future__ import annotations

import time
from typing import Awaitable, Callable, Optional

from src.feeds.polymarket import MarketInfo, OrderbookState
from src.strategy.protocol import BuyDecision, SellDecision
from src.trading.portfolio import Portfolio, Position
from src.utils.db import Database, TradeRecord
from src.utils.logger import setup_logger

log = setup_logger("trading.paper")

# Wait this many seconds after a market expires before asking the API
# for its outcome (gives Polymarket time to publish).
RESOLUTION_DELAY_SEC = 30


def _parse_slug(slug: str) -> tuple[float, int]:
    """Extract (start_time_epoch, interval_sec) from an Up/Down slug like
    "btc-updown-15m-1777965300". Returns (0.0, 0) on failure."""
    if not slug:
        return 0.0, 0
    parts = slug.rsplit("-", 2)
    if len(parts) < 3:
        return 0.0, 0
    label, ts_str = parts[-2], parts[-1]
    interval = 300 if label == "5m" else 900 if label == "15m" else 0
    try:
        start_time = float(ts_str)
    except ValueError:
        return 0.0, 0
    return start_time, interval


class PaperTrader:
    def __init__(self, portfolio: Portfolio, db: Database):
        self.portfolio = portfolio
        self.db = db
        self._pending: dict[int, dict] = {}   # trade_id -> resolution context
        self._watch:   dict[int, dict] = {}   # trade_id -> info (closed early, attend expiry pour real_outcome)

    # ------------------------------------------------------------------
    async def restore_pending(self) -> None:
        rows = await self.db.get_pending(mode="paper")
        for row in rows:
            tid = row["id"]
            if tid in self._pending:
                continue
            entry = float(row.get("entry_price") or 0.0)
            size = float(row.get("size_usd") or 0.0)
            shares = size / entry if entry > 0 else 0.0
            end_t = float(row.get("market_end_time") or 0.0)
            slug = row.get("slug", "")
            # Recover the real market start_time / interval from the slug.
            # The previous heuristic (end_t - (end_t - buy_ts) = buy_ts) was
            # wrong and broke fetch_outcome for restored trades.
            start_t, interval = _parse_slug(slug)
            if interval == 0:
                interval = int(round(end_t - row["timestamp"])) or 300
            if start_t == 0.0:
                start_t = end_t - interval
            self._pending[tid] = {
                "asset": row.get("asset", ""),
                "slug": slug,
                "side": row.get("side", "UP"),
                "interval": interval,
                "start_time": start_t,
                "end_time": end_t,
            }
            self.portfolio.open_positions[tid] = Position(
                trade_id=tid,
                asset=row.get("asset", ""),
                market_id=row["market_id"],
                slug=row.get("slug", ""),
                side=row["side"],
                token_id=row.get("token_id", ""),
                entry_price=entry,
                size_usd=size,
                shares=shares,
                entry_time=row["timestamp"],
                market_end_time=end_t,
            )
        if rows:
            log.info("[Paper] restored %d pending trade(s)", len(rows))

    # ------------------------------------------------------------------
    async def execute_buy(
        self,
        decision: BuyDecision,
        market: MarketInfo,
        ob: OrderbookState,
    ) -> Optional[int]:
        """Simulate fill at the current best ask of the chosen side."""
        side = decision.side.upper()
        if side not in ("UP", "DOWN"):
            log.warning("[Paper] bad side %r — skipping", side)
            return None

        ask = ob.best_ask_up if side == "UP" else ob.best_ask_down
        if ask <= 0 or ask >= 1.0:
            log.warning("[Paper] no/invalid ask for %s/%s — skipping",
                        market.slug, side)
            return None
        if decision.limit_price < ask:
            log.info("[Paper] limit %.4f < ask %.4f — skipping",
                     decision.limit_price, ask)
            return None

        size = max(0.0, float(decision.size_usd))
        if size < 1.0:
            log.info("[Paper] size $%.2f below $1 — skipping", size)
            return None

        token_id = market.token_id_up if side == "UP" else market.token_id_down
        shares = size / ask

        record = TradeRecord(
            asset=market.asset,
            market_id=market.condition_id,
            slug=market.slug,
            side=side,
            token_id=token_id,
            entry_price=ask,
            size_usd=size,
            shares=shares,
            market_end_time=market.end_time,
            reason=decision.reason,
            mode="paper",
        )
        trade_id = await self.db.insert_trade(record)

        pos = Position(
            trade_id=trade_id,
            asset=market.asset,
            market_id=market.condition_id,
            slug=market.slug,
            side=side,
            token_id=token_id,
            entry_price=ask,
            size_usd=size,
            shares=shares,
            entry_time=time.time(),
            market_end_time=market.end_time,
        )
        if not self.portfolio.open(pos):
            await self.db.resolve_trade(trade_id, "cancelled", 0.0)
            return None

        self._pending[trade_id] = {
            "asset": market.asset,
            "slug": market.slug,
            "side": side,
            "interval": market.interval_sec,
            "start_time": market.start_time,
            "end_time": market.end_time,
        }
        log.info("[Paper] BUY %s %s | $%.2f @ %.4f | T-%ds | %s",
                 side, market.slug, size, ask, int(market.time_remaining),
                 decision.reason)
        return trade_id

    # ------------------------------------------------------------------
    async def execute_sell(
        self,
        decision: SellDecision,
        ob: Optional[OrderbookState],
    ) -> Optional[float]:
        tid = decision.trade_id
        info = self._pending.get(tid)
        if not info:
            log.warning("[Paper] sell on unknown trade #%d", tid)
            return None
        pos = self.portfolio.open_positions.get(tid)
        if not pos:
            return None

        side = pos.side
        bid = 0.0
        if ob:
            bid = ob.best_bid_up if side == "UP" else ob.best_bid_down
        if bid <= 0:
            log.warning("[Paper] no bid available for sell #%d", tid)
            return None
        if bid < decision.limit_price:
            log.info("[Paper] sell limit %.4f > bid %.4f — skipping",
                     decision.limit_price, bid)
            return None

        outcome, pnl = self.portfolio.close_at_market(tid, bid)
        if outcome == "error":
            return None
        await self.db.resolve_trade(tid, outcome, pnl,
                                    exit_price=bid, exit_reason=decision.reason)
        # Garde en _watch pour retrouver le vrai résultat marché à l'expiry
        info = self._pending.pop(tid, None)
        if info:
            self._watch[tid] = info
        log.info("[Paper] SELL #%d | exit=%.4f | PnL=%+.2f | %s",
                 tid, bid, pnl, decision.reason)
        return pnl

    # ------------------------------------------------------------------
    async def check_resolutions(
        self,
        fetch_outcome: Callable[[str, float, int], Awaitable[Optional[str]]],
    ) -> list[dict]:
        """Resolve any expired trades against the Polymarket past-results API."""
        now = time.time()
        resolved: list[dict] = []

        # Résolution normale : trades en attente d'expiry
        for tid, info in list(self._pending.items()):
            if now < info["end_time"] + RESOLUTION_DELAY_SEC:
                continue
            outcome = await fetch_outcome(
                info["slug"], info["start_time"], info["interval"]
            )
            if outcome not in ("up", "down"):
                continue
            won = (info["side"] == "UP" and outcome == "up") or \
                  (info["side"] == "DOWN" and outcome == "down")
            res, pnl = self.portfolio.close_at_resolution(tid, won)
            await self.db.resolve_trade(tid, res, pnl,
                                        exit_reason="expiry", real_outcome=outcome)
            self._pending.pop(tid, None)
            resolved.append({
                "trade_id": tid, "outcome": res, "pnl": pnl,
                "side": info["side"], "real_outcome": outcome,
                "slug": info["slug"],
            })
            log.info("[Paper] resolved #%d %s | PnL=%+.2f",
                     tid, res, pnl)

        # Watch : trades fermés tôt — on enregistre quand même le résultat final
        for tid, info in list(self._watch.items()):
            if now < info["end_time"] + RESOLUTION_DELAY_SEC:
                continue
            outcome = await fetch_outcome(
                info["slug"], info["start_time"], info["interval"]
            )
            if outcome not in ("up", "down"):
                continue
            await self.db.update_real_outcome(tid, outcome)
            self._watch.pop(tid, None)
            log.info("[Paper] real_outcome #%d (closed early) → %s", tid, outcome)

        return resolved

    @property
    def pending_count(self) -> int:
        return len(self._pending)
