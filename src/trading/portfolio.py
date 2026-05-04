"""In-memory portfolio: balance, open positions, PnL aggregates."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Optional

from src.utils.logger import setup_logger

log = setup_logger("trading.portfolio")

# Polymarket taker fee: 2% of (1 - p) on fills. Conservative model.
TAKER_FEE_RATE = 0.02


def calc_fee(price: float, rate: float = TAKER_FEE_RATE) -> float:
    """Per-share fee in $. Lower for high-confidence shares."""
    return rate * max(0.0, 1.0 - price)


@dataclass
class Position:
    trade_id: int
    asset: str
    market_id: str
    slug: str
    side: str            # "UP" or "DOWN"
    token_id: str
    entry_price: float
    size_usd: float
    shares: float
    entry_time: float
    market_end_time: float


class Portfolio:
    def __init__(self, initial_balance: float, mode: str = "paper"):
        self.initial_balance = initial_balance
        self.balance = initial_balance
        self.mode = mode
        self.open_positions: dict[int, Position] = {}
        self.total_pnl = 0.0
        self.daily_pnl = 0.0
        self.wins = 0
        self.losses = 0
        self._daily_date = time.strftime("%Y-%m-%d")
        self._peak_balance = initial_balance

    def restore_from_db(self, state: dict) -> None:
        self.wins = int(state.get("wins", 0) or 0)
        self.losses = int(state.get("losses", 0) or 0)
        self.total_pnl = float(state.get("total_pnl", 0.0) or 0.0)
        self.daily_pnl = float(state.get("daily_pnl", 0.0) or 0.0)
        pending = float(state.get("pending_capital", 0.0) or 0.0)
        self.balance = self.initial_balance + self.total_pnl - pending
        self._peak_balance = max(self.balance, self.initial_balance)

    def open(self, p: Position) -> bool:
        self._maybe_reset_daily()
        if p.size_usd > self.balance + 1e-9:
            log.warning("[Portfolio] insufficient balance: need $%.2f have $%.2f",
                        p.size_usd, self.balance)
            return False
        self.balance -= p.size_usd
        self.open_positions[p.trade_id] = p
        return True

    def close_at_resolution(self, trade_id: int, won: bool) -> tuple[str, float]:
        """Binary resolution at expiry."""
        self._maybe_reset_daily()
        p = self.open_positions.pop(trade_id, None)
        if p is None:
            return ("error", 0.0)
        if won:
            gross = p.shares * 1.0
            fee = gross * calc_fee(p.entry_price)
            payout = gross - fee
            pnl = payout - p.size_usd
            self.balance += payout
            self.wins += 1
            outcome = "won"
        else:
            pnl = -p.size_usd
            self.losses += 1
            outcome = "lost"
        self._book(pnl)
        return (outcome, pnl)

    def close_at_market(self, trade_id: int, exit_price: float) -> tuple[str, float]:
        """Early sell at exit_price."""
        self._maybe_reset_daily()
        p = self.open_positions.pop(trade_id, None)
        if p is None:
            return ("error", 0.0)
        gross = p.shares * exit_price
        fee = gross * calc_fee(exit_price)
        net = gross - fee
        pnl = net - p.size_usd
        self.balance += net
        if pnl >= 0:
            self.wins += 1
        else:
            self.losses += 1
        self._book(pnl)
        return ("closed", pnl)

    def _book(self, pnl: float) -> None:
        self.total_pnl += pnl
        self.daily_pnl += pnl
        if self.balance > self._peak_balance:
            self._peak_balance = self.balance

    def _maybe_reset_daily(self) -> None:
        today = time.strftime("%Y-%m-%d")
        if today != self._daily_date:
            self._daily_date = today
            self.daily_pnl = 0.0

    @property
    def open_count(self) -> int:
        return len(self.open_positions)

    @property
    def capital_at_risk(self) -> float:
        return sum(p.size_usd for p in self.open_positions.values())

    def stats(self) -> dict:
        closed = self.wins + self.losses
        wr = self.wins / closed if closed else 0.0
        return {
            "mode": self.mode,
            "balance": round(self.balance, 2),
            "initial_balance": round(self.initial_balance, 2),
            "total_pnl": round(self.total_pnl, 2),
            "daily_pnl": round(self.daily_pnl, 2),
            "wins": self.wins,
            "losses": self.losses,
            "win_rate_pct": round(wr * 100, 1),
            "open_positions": self.open_count,
            "capital_at_risk": round(self.capital_at_risk, 2),
            "peak_balance": round(self._peak_balance, 2),
        }
