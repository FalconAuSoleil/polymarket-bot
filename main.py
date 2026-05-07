"""cryptopoly-bot orchestrator.

Wires:
    feeds  →  tick builder  →  C++ strategy  →  decisions  →  trader  →  DB
                                      │
                                      └─►  dashboard (push)

Run:
    python main.py                # paper mode (default from .env)
    python main.py --mode live    # live, requires POLYMARKET_PRIVATE_KEY
"""

from __future__ import annotations

import argparse
import asyncio
import signal
import sys
import time
from typing import Any

import uvicorn

from src.config import (
    ASSET_PREFIX,
    BINANCE_REST_SYMBOL,
    BINANCE_WS,
    CHAINLINK_ORACLES,
    Config,
    load_config,
)
from src.dashboard.app import app as dash_app, state as dash_state
from src.feeds.binance import BinanceFeed
from src.feeds.chainlink import ChainlinkFeed
from src.feeds.polymarket import MarketInfo, OrderbookState, PolymarketFeed
from src.feeds.price_history import PriceHistory
from src.strategy.bridge import StrategyBridge
from src.strategy.protocol import BuyDecision, SellDecision
from src.trading.paper import PaperTrader
from src.trading.live import LiveTrader
from src.trading.portfolio import Portfolio
from src.utils.db import Database
from src.utils.logger import setup_logger

log = setup_logger("main")


# --------------------------------------------------------------------------
def _build_tick_payload(
    binance: dict[str, BinanceFeed],
    chainlink: dict[str, ChainlinkFeed],
    poly: PolymarketFeed,
    portfolio: Portfolio,
    history: PriceHistory,
) -> dict[str, Any]:
    prices: dict[str, dict[str, Any]] = {}
    for asset, b in binance.items():
        c = chainlink.get(asset)
        # Cross-source spread (arbitrage signal): live Binance vs. last
        # on-chain Chainlink update. Polymarket resolves on Chainlink, so
        # this is the predictive edge window.
        cl_price = c.last_price if c else 0.0
        spread_bps = 0.0
        if cl_price > 0 and b.last_price > 0:
            spread_bps = (b.last_price - cl_price) / cl_price * 10_000.0
        prices[asset] = {
            "binance": b.last_price,
            "binance_ts": b.last_timestamp,
            "chainlink": cl_price,
            "chainlink_ts": c.last_oracle_ts if c else 0.0,
            "oracle_age_sec": c.oracle_age_sec if c else None,
            "binance_chainlink_spread_bps": spread_bps,
            "history": history.export(asset),
        }

    markets_payload: list[dict[str, Any]] = []
    for cid, m in poly.markets.items():
        ob = poly.orderbooks.get(cid, OrderbookState())
        markets_payload.append({
            "condition_id": cid,
            "asset": m.asset,
            "slug": m.slug,
            "interval_sec": m.interval_sec,
            "reference_price": m.reference_price,
            "time_remaining_sec": m.time_remaining,
            "start_time": m.start_time,
            "end_time": m.end_time,
            "accepting_orders": m.accepting_orders,
            "token_id_up": m.token_id_up,
            "token_id_down": m.token_id_down,
            "best_bid_up": ob.best_bid_up, "best_ask_up": ob.best_ask_up,
            "best_bid_down": ob.best_bid_down, "best_ask_down": ob.best_ask_down,
            "depth_bid_up": ob.depth_bid_up, "depth_ask_up": ob.depth_ask_up,
            "depth_bid_down": ob.depth_bid_down, "depth_ask_down": ob.depth_ask_down,
            "mid_up": ob.mid_up,
            "spread_up": ob.spread_up, "spread_down": ob.spread_down,
            "tick_size": ob.tick_size,
            "neg_risk": ob.neg_risk,
        })

    portfolio_payload: dict[str, Any] = {
        **portfolio.stats(),
        "open_positions": [
            {
                "trade_id": p.trade_id,
                "asset": p.asset,
                "condition_id": p.market_id,
                "slug": p.slug,
                "side": p.side,
                "entry_price": p.entry_price,
                "size_usd": p.size_usd,
                "shares": p.shares,
                "market_end_time": p.market_end_time,
                "time_remaining_sec": max(0.0, p.market_end_time - time.time()),
            }
            for p in portfolio.open_positions.values()
        ],
    }
    return {
        "prices": prices,
        "markets": markets_payload,
        "portfolio": portfolio_payload,
    }


# --------------------------------------------------------------------------
async def main_loop(cfg: Config) -> None:
    # ── DB
    db = Database(cfg.db_path)
    await db.connect()

    # ── Portfolio
    portfolio = Portfolio(cfg.paper_balance, mode=cfg.mode)
    state = await db.load_portfolio_state(cfg.mode)
    portfolio.restore_from_db(state)
    log.info("[Main] portfolio restored: %s", portfolio.stats())

    # ── Feeds
    binance: dict[str, BinanceFeed] = {}
    chainlink: dict[str, ChainlinkFeed] = {}
    feed_tasks: list[asyncio.Task] = []
    for asset in cfg.assets:
        ws = BINANCE_WS.get(asset)
        if not ws:
            log.warning("[Main] no Binance WS for %s — skipping", asset)
            continue
        b = BinanceFeed(asset, ws)
        binance[asset] = b
        feed_tasks.append(asyncio.create_task(b.start()))

        contract = CHAINLINK_ORACLES.get(asset)
        if contract:
            c = ChainlinkFeed(asset, contract, BINANCE_REST_SYMBOL[asset])
            chainlink[asset] = c
            feed_tasks.append(asyncio.create_task(c.start()))

    poly = PolymarketFeed(cfg.asset_intervals, ASSET_PREFIX)
    feed_tasks.append(asyncio.create_task(poly.start()))

    # 60-min @ 1Hz rolling Binance price buffer (exposed to C++ each tick)
    history = PriceHistory(binance)
    await history.start()

    # ── Trader
    if cfg.mode == "live":
        trader = LiveTrader(portfolio, db, cfg.polymarket)
        await trader.start()
    else:
        trader = PaperTrader(portfolio, db)
    await trader.restore_pending()

    # ── Strategy
    bridge = StrategyBridge(
        cfg.strategy.binary_path,
        timeout_sec=cfg.strategy.timeout_sec,
        assets=cfg.assets,
        mode=cfg.mode,
    )
    await bridge.start()

    # ── Dashboard
    dash_state.attach_db(db)
    await dash_state.refresh_from_db()
    await dash_state.push_portfolio(portfolio.stats())
    await dash_state.push_strategy_status(bridge.alive)

    uvicorn_cfg = uvicorn.Config(
        dash_app, host=cfg.dashboard_host, port=cfg.dashboard_port,
        log_level="warning", lifespan="off",
    )
    server = uvicorn.Server(uvicorn_cfg)
    server_task = asyncio.create_task(server.serve())
    log.info("[Main] dashboard at http://%s:%d",
             cfg.dashboard_host, cfg.dashboard_port)

    # ── Main tick loop
    stop_event = asyncio.Event()

    def _stop(*_: Any) -> None:
        stop_event.set()

    try:
        loop = asyncio.get_event_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _stop)
            except NotImplementedError:
                # Windows — fall back to KeyboardInterrupt
                pass
    except Exception:
        pass

    try:
        while not stop_event.is_set():
            t0 = time.time()
            payload = _build_tick_payload(binance, chainlink, poly, portfolio, history)

            # Update feed status pills
            await dash_state.push_feeds({
                "binance":   any(b.last_price > 0 for b in binance.values()),
                "chainlink": any(c.last_price > 0 for c in chainlink.values()),
                "polymarket": len(poly.markets) > 0,
            })
            await dash_state.push_markets(payload["markets"])

            # Talk to C++
            try:
                decisions = await bridge.send_tick(
                    ts=t0,
                    prices=payload["prices"],
                    markets=payload["markets"],
                    portfolio=payload["portfolio"],
                )
            except RuntimeError as e:
                log.error("[Main] strategy error: %s", e)
                await dash_state.push_strategy_status(False)
                break

            await dash_state.push_strategy_status(bridge.alive)

            # Apply decisions
            for d in decisions:
                if isinstance(d, BuyDecision):
                    market = poly.markets.get(d.condition_id)
                    ob = poly.orderbooks.get(d.condition_id)
                    if not market or not ob:
                        log.warning("[Main] BUY on unknown market %s", d.condition_id[:12])
                        continue
                    tid = await trader.execute_buy(d, market, ob)
                    if tid is not None:
                        await dash_state.push_decision("buy", {
                            "trade_id": tid, "side": d.side,
                            "limit_price": d.limit_price,
                            "size_usd": d.size_usd, "reason": d.reason,
                            "slug": market.slug,
                        })
                        # Surface the pending trade in the dashboard
                        # immediately (otherwise it only appears once
                        # the market resolves).
                        entry = (ob.best_ask_up if d.side == "UP"
                                 else ob.best_ask_down)
                        await dash_state.push_trade({
                            "id": tid,
                            "timestamp": time.time(),
                            "asset": market.asset,
                            "slug": market.slug,
                            "side": d.side,
                            "entry_price": entry,
                            "size_usd": d.size_usd,
                            "pnl": None,
                            "outcome": "pending",
                            "reason": d.reason,
                        })
                elif isinstance(d, SellDecision):
                    pos = portfolio.open_positions.get(d.trade_id)
                    ob = poly.orderbooks.get(pos.market_id) if pos else None
                    pnl = await trader.execute_sell(d, ob)
                    await dash_state.push_decision("sell", {
                        "trade_id": d.trade_id,
                        "limit_price": d.limit_price,
                        "reason": d.reason, "pnl": pnl,
                    })
                    if pnl is not None:
                        # Sell executé — recharge les trades depuis la DB
                        await dash_state.refresh_from_db()
                        await dash_state.push_portfolio(portfolio.stats())

            # Resolve expired markets
            resolved = await trader.check_resolutions(poly.fetch_outcome)
            if resolved:
                await dash_state.refresh_from_db()
                for r in resolved:
                    await dash_state.push_trade({"id": r["trade_id"], **r})

            # Snapshot portfolio
            await dash_state.push_portfolio(portfolio.stats())

            # Pace
            elapsed = time.time() - t0
            await asyncio.sleep(max(0.0, cfg.strategy.tick_interval_sec - elapsed))
    except KeyboardInterrupt:
        pass
    finally:
        log.info("[Main] shutting down…")
        await bridge.stop()
        for asset, b in binance.items():
            await b.stop()
        for asset, c in chainlink.items():
            await c.stop()
        await poly.stop()
        await history.stop()
        for t in feed_tasks:
            t.cancel()
        server.should_exit = True
        try:
            await asyncio.wait_for(server_task, timeout=2.0)
        except asyncio.TimeoutError:
            pass
        await db.close()


# --------------------------------------------------------------------------
def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="cryptopoly-bot")
    p.add_argument("--mode", choices=["paper", "live"], default=None)
    return p.parse_args()


def main() -> None:
    args = parse_args()
    cfg = load_config()
    if args.mode:
        cfg = cfg.__class__(**{**cfg.__dict__, "mode": args.mode})
    log.info("[Main] starting | mode=%s | assets=%s | strategy=%s",
             cfg.mode, cfg.assets, cfg.strategy.binary_path)
    try:
        asyncio.run(main_loop(cfg))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
