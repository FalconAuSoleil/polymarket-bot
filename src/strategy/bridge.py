"""Subprocess manager for the C++ strategy binary.

Runs the binary as a child process and exchanges newline-delimited JSON
over its stdin/stdout. stderr is forwarded to our logger so the C++ side
can debug freely with `std::cerr`.

The dialogue is synchronous: `send_tick()` blocks (asynchronously) until
the C++ side writes a `tick_done` sentinel, returning the list of decisions
emitted in the meantime.
"""

from __future__ import annotations

import asyncio
import json
import math
import sys
from pathlib import Path
from typing import Any, Optional


def _clean(obj: Any) -> Any:
    """Strip JSON-incompatible floats (NaN, +/-Inf) recursively. They become
    null. nlohmann/json on the C++ side rejects the non-standard `Infinity`
    literal that python's json module would otherwise emit."""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_clean(v) for v in obj]
    return obj

from src.strategy.protocol import (
    BuyDecision,
    LogMessage,
    SellDecision,
    make_hello,
    make_shutdown,
    make_tick,
    parse_decision,
)
from src.utils.logger import setup_logger

log = setup_logger("strategy.bridge")


class StrategyBridge:
    """Owns the C++ child process. Use `start` / `send_tick` / `stop`."""

    def __init__(
        self,
        binary_path: Path,
        timeout_sec: float = 5.0,
        assets: Optional[list[str]] = None,
        mode: str = "paper",
    ):
        self.binary_path = binary_path
        self.timeout_sec = timeout_sec
        self.assets = assets or []
        self.mode = mode
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._stderr_task: Optional[asyncio.Task] = None
        self._lock = asyncio.Lock()
        self._alive = False

    @property
    def alive(self) -> bool:
        return self._alive and self._proc is not None and self._proc.returncode is None

    async def start(self) -> None:
        if not self.binary_path.exists():
            raise FileNotFoundError(
                f"Strategy binary not found at {self.binary_path}. "
                f"Build it with: cmake -S strategy -B strategy/build "
                f"&& cmake --build strategy/build"
            )
        log.info("[Bridge] launching %s", self.binary_path)
        self._proc = await asyncio.create_subprocess_exec(
            str(self.binary_path),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        self._alive = True
        self._stderr_task = asyncio.create_task(self._pump_stderr())
        await self._send(make_hello(self.assets, self.mode))

    async def stop(self) -> None:
        if not self._proc:
            return
        try:
            await self._send(make_shutdown())
        except Exception:
            pass
        self._alive = False
        try:
            await asyncio.wait_for(self._proc.wait(), timeout=2.0)
        except asyncio.TimeoutError:
            log.warning("[Bridge] strategy did not exit cleanly, killing")
            self._proc.kill()
            await self._proc.wait()
        if self._stderr_task:
            self._stderr_task.cancel()
        log.info("[Bridge] stopped")

    async def send_tick(
        self,
        *,
        ts: float,
        prices: dict[str, dict[str, Any]],
        markets: list[dict[str, Any]],
        portfolio: dict[str, Any],
    ) -> list[Any]:
        """Send a tick, collect decisions until tick_done."""
        if not self.alive:
            raise RuntimeError("strategy not running")
        async with self._lock:
            await self._send(make_tick(
                ts=ts, prices=prices, markets=markets, portfolio=portfolio,
            ))
            decisions: list[Any] = []
            try:
                while True:
                    line = await asyncio.wait_for(
                        self._proc.stdout.readline(),
                        timeout=self.timeout_sec,
                    )
                    if not line:
                        self._alive = False
                        raise RuntimeError("strategy died (EOF on stdout)")
                    try:
                        obj = json.loads(line.decode("utf-8").strip())
                    except json.JSONDecodeError as e:
                        log.warning("[Bridge] bad JSON from strategy: %s | %r",
                                    e, line[:200])
                        continue
                    t = obj.get("type", "")
                    if t == "tick_done":
                        return decisions
                    parsed = parse_decision(obj)
                    if isinstance(parsed, LogMessage):
                        lvl = {
                            "debug": log.debug, "info": log.info,
                            "warning": log.warning, "error": log.error,
                        }.get(parsed.level, log.info)
                        lvl("[strategy] %s", parsed.message)
                    elif parsed is not None:
                        decisions.append(parsed)
                    else:
                        log.debug("[Bridge] unknown msg type: %s", t)
            except asyncio.TimeoutError:
                log.error("[Bridge] strategy timed out (%.1fs) — no tick_done",
                          self.timeout_sec)
                return decisions

    # ------------------------------------------------------------------
    async def _send(self, obj: dict[str, Any]) -> None:
        if not self._proc or not self._proc.stdin:
            raise RuntimeError("strategy stdin not open")
        # `allow_nan=False` would raise; we want to silently clean instead.
        # nlohmann/json rejects the non-standard `Infinity` / `NaN` literals
        # that python's json module emits by default, so we pre-sanitise.
        line = (json.dumps(_clean(obj), separators=(",", ":")) + "\n").encode("utf-8")
        self._proc.stdin.write(line)
        await self._proc.stdin.drain()

    async def _pump_stderr(self) -> None:
        if not self._proc or not self._proc.stderr:
            return
        try:
            async for line in self._proc.stderr:
                msg = line.decode("utf-8", errors="replace").rstrip()
                if msg:
                    log.info("[strategy.stderr] %s", msg)
        except asyncio.CancelledError:
            pass
        except Exception as e:
            log.debug("[Bridge] stderr pump ended: %s", e)
