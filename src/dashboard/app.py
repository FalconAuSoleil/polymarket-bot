"""FastAPI dashboard: portfolio, open positions, recent trades, feeds, markets.

Push model: the orchestrator calls `state.update_*` after each tick and the
dashboard rebroadcasts to all WebSocket clients. The HTTP endpoints serve
the initial snapshot when the page loads.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse

from src.utils.logger import setup_logger

log = setup_logger("dashboard")

TEMPLATES = Path(__file__).parent / "templates"
app = FastAPI(title="cryptopoly-bot")


class DashboardState:
    def __init__(self):
        self.portfolio: dict[str, Any] = {}
        self.recent_trades: list[dict] = []
        self.equity_curve: list[dict] = []
        self.markets: list[dict] = []
        self.feeds: dict[str, bool] = {}
        self.last_decision: dict[str, Any] = {}
        self.strategy_alive: bool = False
        self._ws: list[WebSocket] = []
        self._db = None

    def attach_db(self, db) -> None:
        self._db = db

    async def refresh_from_db(self) -> None:
        if not self._db:
            return
        self.recent_trades = await self._db.get_recent(100)
        self.equity_curve = await self._db.get_equity(self.portfolio.get("mode", "paper"))

    async def broadcast(self, payload: dict) -> None:
        if not self._ws:
            return
        msg = json.dumps(payload, default=str)
        dead: list[WebSocket] = []
        for ws in self._ws:
            try:
                await ws.send_text(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            try:
                self._ws.remove(ws)
            except ValueError:
                pass

    async def push_portfolio(self, stats: dict) -> None:
        self.portfolio = stats
        await self.broadcast({"type": "portfolio", "data": stats})

    async def push_markets(self, markets: list[dict]) -> None:
        self.markets = markets
        await self.broadcast({"type": "markets", "data": markets})

    async def push_feeds(self, feeds: dict) -> None:
        self.feeds = feeds
        await self.broadcast({"type": "feeds", "data": feeds})

    async def push_trade(self, trade: dict) -> None:
        # Replace by id if present, else prepend
        tid = trade.get("id")
        if tid is not None:
            self.recent_trades = [t for t in self.recent_trades if t.get("id") != tid]
        self.recent_trades.insert(0, trade)
        self.recent_trades = self.recent_trades[:100]
        await self.broadcast({"type": "trade", "data": trade})

    async def push_decision(self, kind: str, payload: dict) -> None:
        self.last_decision = {"kind": kind, **payload, "ts": time.time()}
        await self.broadcast({"type": "decision", "data": self.last_decision})

    async def push_strategy_status(self, alive: bool) -> None:
        self.strategy_alive = alive
        await self.broadcast({"type": "strategy", "data": {"alive": alive}})

    def snapshot(self) -> dict:
        return {
            "portfolio": self.portfolio,
            "recent_trades": self.recent_trades[:50],
            "equity_curve": self.equity_curve[-300:],
            "markets": self.markets,
            "feeds": self.feeds,
            "last_decision": self.last_decision,
            "strategy_alive": self.strategy_alive,
            "server_time": time.time(),
        }


state = DashboardState()


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse((TEMPLATES / "index.html").read_text(encoding="utf-8"))


@app.get("/api/state")
async def api_state() -> dict:
    return state.snapshot()


@app.get("/api/trades")
async def api_trades() -> dict:
    return {"trades": state.recent_trades}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket) -> None:
    await ws.accept()
    state._ws.append(ws)
    try:
        await ws.send_text(json.dumps({
            "type": "init", "data": state.snapshot(),
        }, default=str))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        try:
            state._ws.remove(ws)
        except ValueError:
            pass
