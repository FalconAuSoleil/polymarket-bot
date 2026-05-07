"""SQLite store for trades and portfolio snapshots.

Single source of truth for closed and pending bets. No firehose / signal
table — the C++ strategy is stateless from the DB's perspective and rebuilds
its own state from ticks.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Optional

import aiosqlite


_SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp       REAL    NOT NULL,
    asset           TEXT    NOT NULL DEFAULT '',
    market_id       TEXT    NOT NULL,
    slug            TEXT    NOT NULL DEFAULT '',
    side            TEXT    NOT NULL,
    token_id        TEXT    NOT NULL DEFAULT '',
    entry_price     REAL    NOT NULL,
    size_usd        REAL    NOT NULL,
    shares          REAL    NOT NULL DEFAULT 0,
    reason          TEXT    NOT NULL DEFAULT '',
    mode            TEXT    NOT NULL DEFAULT 'paper',
    outcome         TEXT    NOT NULL DEFAULT 'pending',
    pnl             REAL    NOT NULL DEFAULT 0.0,
    exit_price      REAL    NOT NULL DEFAULT 0.0,
    exit_reason     TEXT    NOT NULL DEFAULT '',
    resolved_at     REAL,
    market_end_time REAL    NOT NULL DEFAULT 0,
    real_outcome    TEXT    NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp     REAL NOT NULL,
    balance       REAL NOT NULL,
    open_count    INTEGER NOT NULL,
    total_pnl     REAL NOT NULL,
    daily_pnl     REAL NOT NULL,
    mode          TEXT NOT NULL DEFAULT 'paper'
);

CREATE INDEX IF NOT EXISTS idx_trades_ts      ON trades(timestamp);
CREATE INDEX IF NOT EXISTS idx_trades_outcome ON trades(outcome);
CREATE INDEX IF NOT EXISTS idx_snap_ts        ON portfolio_snapshots(timestamp);
"""


@dataclass
class TradeRecord:
    asset: str
    market_id: str
    slug: str
    side: str            # "UP" or "DOWN"
    token_id: str
    entry_price: float
    size_usd: float
    shares: float
    market_end_time: float
    reason: str = ""
    mode: str = "paper"
    timestamp: float = field(default_factory=time.time)
    outcome: str = "pending"
    pnl: float = 0.0
    exit_price: float = 0.0
    exit_reason: str = ""
    resolved_at: Optional[float] = None
    id: Optional[int] = None


class Database:
    """Async SQLite wrapper. Single connection, WAL mode."""

    def __init__(self, path: Path):
        self.path = path
        self._db: Optional[aiosqlite.Connection] = None

    async def connect(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = await aiosqlite.connect(str(self.path))
        self._db.row_factory = aiosqlite.Row
        await self._db.execute("PRAGMA journal_mode=WAL")
        await self._db.execute("PRAGMA synchronous=NORMAL")
        await self._db.executescript(_SCHEMA)
        await self._db.commit()
        # Migration: add real_outcome column to existing DBs
        try:
            await self._db.execute(
                "ALTER TABLE trades ADD COLUMN real_outcome TEXT NOT NULL DEFAULT ''"
            )
            await self._db.commit()
        except Exception:
            pass  # column already exists

    async def close(self) -> None:
        if self._db:
            await self._db.close()
            self._db = None

    async def insert_trade(self, t: TradeRecord) -> int:
        d = asdict(t)
        d.pop("id", None)
        cols = ", ".join(d.keys())
        ph = ", ".join("?" for _ in d)
        cur = await self._db.execute(
            f"INSERT INTO trades ({cols}) VALUES ({ph})", list(d.values())
        )
        await self._db.commit()
        return cur.lastrowid

    async def resolve_trade(
        self,
        trade_id: int,
        outcome: str,
        pnl: float,
        exit_price: float = 0.0,
        exit_reason: str = "",
        real_outcome: str = "",
    ) -> None:
        await self._db.execute(
            "UPDATE trades SET outcome=?, pnl=?, exit_price=?, exit_reason=?, "
            "resolved_at=?, real_outcome=? WHERE id=?",
            (outcome, pnl, exit_price, exit_reason, time.time(), real_outcome, trade_id),
        )
        await self._db.commit()

    async def update_real_outcome(self, trade_id: int, real_outcome: str) -> None:
        """Met à jour le vrai résultat marché (up/down) pour un trade fermé tôt."""
        await self._db.execute(
            "UPDATE trades SET real_outcome=? WHERE id=?",
            (real_outcome, trade_id),
        )
        await self._db.commit()

    async def get_pending(self, mode: str) -> list[dict]:
        cur = await self._db.execute(
            "SELECT * FROM trades WHERE outcome='pending' AND mode=? "
            "ORDER BY timestamp ASC",
            (mode,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_recent(self, limit: int = 100) -> list[dict]:
        cur = await self._db.execute(
            "SELECT * FROM trades ORDER BY timestamp DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in await cur.fetchall()]

    async def get_stats(self, mode: str) -> dict:
        cur = await self._db.execute(
            "SELECT "
            "  COUNT(*) AS total, "
            "  SUM(CASE WHEN outcome='won' THEN 1 ELSE 0 END) AS wins, "
            "  SUM(CASE WHEN outcome='lost' THEN 1 ELSE 0 END) AS losses, "
            "  COALESCE(SUM(pnl), 0) AS total_pnl "
            "FROM trades WHERE mode=? AND outcome != 'pending'",
            (mode,),
        )
        row = await cur.fetchone()
        return dict(row) if row else {}

    async def insert_snapshot(
        self,
        balance: float,
        open_count: int,
        total_pnl: float,
        daily_pnl: float,
        mode: str,
    ) -> None:
        await self._db.execute(
            "INSERT INTO portfolio_snapshots "
            "(timestamp, balance, open_count, total_pnl, daily_pnl, mode) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (time.time(), balance, open_count, total_pnl, daily_pnl, mode),
        )
        await self._db.commit()

    async def get_equity(self, mode: str, limit: int = 500) -> list[dict]:
        cur = await self._db.execute(
            "SELECT timestamp, balance, total_pnl FROM portfolio_snapshots "
            "WHERE mode=? ORDER BY timestamp DESC LIMIT ?",
            (mode, limit),
        )
        rows = await cur.fetchall()
        return [dict(r) for r in reversed(list(rows))]

    async def load_portfolio_state(self, mode: str) -> dict:
        """Reconstruct portfolio aggregates from trades + snapshots."""
        cur = await self._db.execute(
            "SELECT "
            "  COALESCE(SUM(CASE WHEN outcome='won' THEN 1 ELSE 0 END), 0) AS wins, "
            "  COALESCE(SUM(CASE WHEN outcome='lost' THEN 1 ELSE 0 END), 0) AS losses, "
            "  COALESCE(SUM(CASE WHEN outcome != 'pending' THEN pnl ELSE 0 END), 0) AS total_pnl, "
            "  COALESCE(SUM(CASE WHEN outcome = 'pending' THEN size_usd ELSE 0 END), 0) AS pending_capital "
            "FROM trades WHERE mode=?",
            (mode,),
        )
        row = await cur.fetchone()
        stats = dict(row) if row else {
            "wins": 0, "losses": 0, "total_pnl": 0.0, "pending_capital": 0.0,
        }

        today = time.strftime("%Y-%m-%d")
        cur = await self._db.execute(
            "SELECT COALESCE(SUM(pnl), 0) AS daily_pnl FROM trades "
            "WHERE mode=? AND outcome != 'pending' "
            "AND date(timestamp, 'unixepoch', 'localtime') = ?",
            (mode, today),
        )
        row = await cur.fetchone()
        stats["daily_pnl"] = dict(row)["daily_pnl"] if row else 0.0
        return stats
