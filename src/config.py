"""Single source of truth for runtime configuration."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv

load_dotenv()

REPO_ROOT = Path(__file__).resolve().parents[1]


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


def _env_float(key: str, default: float) -> float:
    try:
        return float(os.environ.get(key, default))
    except (TypeError, ValueError):
        return default


def _env_int(key: str, default: int) -> int:
    try:
        return int(float(os.environ.get(key, default)))
    except (TypeError, ValueError):
        return default


def _env_list(key: str, default: str = "") -> list[str]:
    raw = os.environ.get(key, default).strip()
    if not raw:
        return []
    return [s.strip().upper() for s in raw.split(",") if s.strip()]


# Chainlink aggregator contract addresses on Polygon mainnet
CHAINLINK_ORACLES: dict[str, str] = {
    "BTC": "0xc907E116054Ad103354f2D350FD2514433D57F6f",
    "ETH": "0xF9680D99D6C9589e2a93a78A04A279e509205945",
    "SOL": "0x10C8264C0935b3B9870013e057f330Ff3e9C56dC",
    "XRP": "0x785ba89291f676b5386652eB12b30cF361020694",
}

# Polymarket slug prefix per asset
ASSET_PREFIX: dict[str, str] = {
    "BTC": "btc",
    "ETH": "eth",
    "SOL": "sol",
    "XRP": "xrp",
}

# Binance WS endpoint per asset
BINANCE_WS: dict[str, str] = {
    "BTC": "wss://stream.binance.com:9443/ws/btcusdt@trade",
    "ETH": "wss://stream.binance.com:9443/ws/ethusdt@trade",
    "SOL": "wss://stream.binance.com:9443/ws/solusdt@trade",
    "XRP": "wss://stream.binance.com:9443/ws/xrpusdt@trade",
}

BINANCE_REST_SYMBOL: dict[str, str] = {
    "BTC": "BTCUSDT",
    "ETH": "ETHUSDT",
    "SOL": "SOLUSDT",
    "XRP": "XRPUSDT",
}


@dataclass(frozen=True)
class PolymarketConfig:
    private_key: str = ""
    wallet_address: str = ""
    funder: str = ""
    signature_type: int = 1
    polygon_rpc: str = "https://polygon.drpc.org"
    clob_url: str = "https://clob.polymarket.com"
    gamma_url: str = "https://gamma-api.polymarket.com"


@dataclass(frozen=True)
class StrategyConfig:
    binary_path: Path
    tick_interval_sec: float
    timeout_sec: float


@dataclass(frozen=True)
class Config:
    mode: str
    paper_balance: float
    assets: list[str]
    asset_intervals: dict[str, tuple[int, ...]]
    polymarket: PolymarketConfig
    strategy: StrategyConfig
    db_path: Path
    dashboard_host: str
    dashboard_port: int
    log_level: str


def _resolve_binary(path: Path) -> Path:
    """Find the strategy binary across single-config (Make/Ninja) and
    multi-config (MSVC/Xcode) CMake layouts.

    Tries, in order: the literal path, the same with `.exe`, and the
    common multi-config subdirs (`Release/`, `RelWithDebInfo/`, `Debug/`)
    each with and without `.exe`. Returns the first match, or the original
    path unchanged if nothing exists yet (so the error message at startup
    is still informative).
    """
    if path.exists():
        return path
    parent, stem = path.parent, path.stem
    candidates: list[Path] = [path.with_suffix(".exe")]
    for sub in ("Release", "RelWithDebInfo", "Debug"):
        candidates.append(parent / sub / stem)
        candidates.append(parent / sub / f"{stem}.exe")
    for c in candidates:
        if c.exists():
            return c
    return path


def load_config() -> Config:
    assets = _env_list("ASSETS", "BTC")
    if not assets:
        assets = ["BTC"]

    asset_intervals: dict[str, tuple[int, ...]] = {}
    for a in assets:
        raw = os.environ.get(f"INTERVALS_{a}", "")
        if raw:
            ivs = tuple(int(s) for s in raw.split(",") if s.strip())
        else:
            ivs = (300, 900) if a == "BTC" else (900,)
        asset_intervals[a] = ivs

    bin_path = Path(_env("STRATEGY_BIN", "strategy/build/cryptopoly_strategy"))
    if not bin_path.is_absolute():
        bin_path = REPO_ROOT / bin_path
    bin_path = _resolve_binary(bin_path)

    db_path = Path(_env("DB_PATH", "data/cryptopoly.db"))
    if not db_path.is_absolute():
        db_path = REPO_ROOT / db_path

    return Config(
        mode=_env("TRADING_MODE", "paper").lower(),
        paper_balance=_env_float("PAPER_INITIAL_BALANCE", 1000.0),
        assets=assets,
        asset_intervals=asset_intervals,
        polymarket=PolymarketConfig(
            private_key=_env("POLYMARKET_PRIVATE_KEY"),
            wallet_address=_env("POLYMARKET_WALLET_ADDRESS"),
            funder=_env("POLYMARKET_FUNDER"),
            signature_type=_env_int("POLYMARKET_SIGNATURE_TYPE", 1),
            polygon_rpc=_env("POLYGON_RPC", "https://polygon.drpc.org"),
        ),
        strategy=StrategyConfig(
            binary_path=bin_path,
            tick_interval_sec=_env_float("STRATEGY_TICK_INTERVAL_SEC", 2.0),
            timeout_sec=_env_float("STRATEGY_TIMEOUT_SEC", 5.0),
        ),
        db_path=db_path,
        dashboard_host=_env("DASHBOARD_HOST", "127.0.0.1"),
        dashboard_port=_env_int("DASHBOARD_PORT", 8080),
        log_level=_env("LOG_LEVEL", "INFO"),
    )
