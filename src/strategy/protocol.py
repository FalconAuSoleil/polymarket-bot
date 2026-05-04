"""Wire protocol between the Python infrastructure and the C++ strategy.

Transport: NDJSON over the C++ binary's stdin/stdout. One JSON object per
line, no embedded newlines. UTF-8.

Dialogue is strictly synchronous and turn-based:

    Python  ──► {"type":"hello", ...}
    Python  ──► {"type":"tick",  ...}
    C++     ──► {"type":"buy"|"sell"|"log", ...}      [zero or more]
    C++     ──► {"type":"tick_done"}                   [sentinel]
    Python  ──► {"type":"tick", ...}                   [next round]
    ...
    Python  ──► {"type":"shutdown"}
    C++     ──► (exit)

The C++ side MUST emit exactly one `tick_done` per `tick`. Decisions
emitted between are processed in arrival order; everything after `tick_done`
is held until the next round.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

PROTOCOL_VERSION = 1


# --------------------------------------------------------------------------
# Outbound (Python → C++)
# --------------------------------------------------------------------------

def make_hello(assets: list[str], mode: str) -> dict[str, Any]:
    return {
        "type": "hello",
        "protocol_version": PROTOCOL_VERSION,
        "assets": assets,
        "mode": mode,
    }


def make_tick(
    *,
    ts: float,
    prices: dict[str, dict[str, Any]],   # asset -> {"binance":..., "chainlink":..., "oracle_age":...}
    markets: list[dict[str, Any]],       # one per active Polymarket market
    portfolio: dict[str, Any],
) -> dict[str, Any]:
    return {
        "type": "tick",
        "ts": ts,
        "prices": prices,
        "markets": markets,
        "portfolio": portfolio,
    }


def make_shutdown() -> dict[str, Any]:
    return {"type": "shutdown"}


# --------------------------------------------------------------------------
# Inbound (C++ → Python) — typed dataclasses for the parsed decisions.
# --------------------------------------------------------------------------

@dataclass
class BuyDecision:
    condition_id: str
    side: str            # "UP" or "DOWN"
    limit_price: float   # cap on buy fill (probability units, 0..1)
    size_usd: float
    reason: str = ""


@dataclass
class SellDecision:
    trade_id: int
    limit_price: float   # floor on sell fill (probability units, 0..1)
    reason: str = ""


@dataclass
class LogMessage:
    level: str           # debug | info | warning | error
    message: str


def parse_decision(obj: dict[str, Any]) -> Optional[Any]:
    """Return a dataclass for a known message, None for unknown / sentinels."""
    t = obj.get("type", "")
    if t == "buy":
        try:
            return BuyDecision(
                condition_id=str(obj["condition_id"]),
                side=str(obj["side"]).upper(),
                limit_price=float(obj["limit_price"]),
                size_usd=float(obj["size_usd"]),
                reason=str(obj.get("reason", "")),
            )
        except (KeyError, ValueError, TypeError):
            return None
    if t == "sell":
        try:
            return SellDecision(
                trade_id=int(obj["trade_id"]),
                limit_price=float(obj["limit_price"]),
                reason=str(obj.get("reason", "")),
            )
        except (KeyError, ValueError, TypeError):
            return None
    if t == "log":
        return LogMessage(
            level=str(obj.get("level", "info")).lower(),
            message=str(obj.get("message", "")),
        )
    return None
