# cryptopoly-bot

Polymarket Up/Down trading bot, built around a **C++ strategy core** that
you own. Python handles all the boring infrastructure (data ingestion,
order execution, persistence, dashboard). Your C++ binary makes every
buy/sell decision.

```
Binance WS ──┐
Chainlink   ──┼──► Python feeds ──► tick (NDJSON / stdio) ──► YOUR C++ STRATEGY ──► decisions
Polymarket  ──┘                          ▲                         │
                                         └── portfolio + open positions ──┘
                                                                   │
                                                          SQLite ◄─┴─► Dashboard
```

## Layout

```
cryptopoly-bot/
├── main.py                       # orchestrator — runs everything
├── src/
│   ├── config.py                 # .env loader, oracle/asset registry
│   ├── feeds/                    # binance, chainlink, polymarket
│   ├── strategy/
│   │   ├── protocol.py           # NDJSON schema (Python side)
│   │   └── bridge.py             # spawns the C++ binary, exchanges ticks
│   ├── trading/                  # portfolio, paper trader, live stub
│   ├── dashboard/                # FastAPI + WebSocket UI
│   └── utils/                    # logger, SQLite store
└── strategy/                     # ── YOUR C++ CODE LIVES HERE ──
    ├── CMakeLists.txt
    ├── include/
    │   ├── protocol.hpp          # tick / market / portfolio / decision types
    │   └── strategy.hpp          # the Strategy interface to implement
    └── src/
        ├── main.cpp              # stdio loop — don't touch
        ├── protocol.cpp          # JSON ↔ struct — don't touch
        └── strategy_default.cpp  # ◄── replace this with your logic
```

## Quick start

### 1. Python deps

```bash
pip install -r requirements.txt
cp .env.example .env
```

The defaults run in `paper` mode against BTC + ETH and need no secrets.

### 2. Build the C++ strategy

```bash
cmake -S strategy -B strategy/build
cmake --build strategy/build --config Release
```

Produces `strategy/build/cryptopoly_strategy(.exe)`. CMake fetches
`nlohmann/json` automatically — no system install required.

### 3. Run

```bash
python main.py
```

Open the dashboard: <http://127.0.0.1:8081> (port from `.env`).

### 4. Iterate on your strategy

Edit `strategy/src/strategy_default.cpp` (or add new `.cpp` files alongside
— `CMakeLists.txt` globs them). Rebuild, restart `python main.py`.

## Protocol

The C++ binary speaks NDJSON over stdin/stdout. One JSON object per line.

**Python → C++ (one tick every `STRATEGY_TICK_INTERVAL_SEC`):**

```json
{"type":"tick","ts":1714838400.12,
 "prices":{"BTC":{"binance":67234.5,"chainlink":67200.0,"oracle_age_sec":12.4}},
 "markets":[{"condition_id":"0x...","asset":"BTC","slug":"btc-updown-5m-...",
             "interval_sec":300,"reference_price":67200.0,
             "time_remaining_sec":145.2,
             "best_bid_up":0.51,"best_ask_up":0.53, ... }],
 "portfolio":{"balance":98.40,"open_positions":[ ... ]}}
```

**C++ → Python (zero or more, then a `tick_done` sentinel):**

```json
{"type":"buy","condition_id":"0x...","side":"UP","limit_price":0.53,
 "size_usd":4.0,"reason":"momentum confirmed"}
{"type":"sell","trade_id":17,"limit_price":0.59,"reason":"take profit"}
{"type":"log","level":"info","message":"hello"}
{"type":"tick_done"}
```

Python blocks until `tick_done` arrives, then proceeds — strict turn-based
dialogue, no race conditions.

The C++ process **runs continuously** between ticks, so you can keep
arbitrary rolling state on the `Strategy` instance (moving averages, regime
flags, multi-tick confirmation logic, etc).

## Trading modes

- **paper** (default): simulates fills against the live orderbook snapshot.
  Resolutions come from the real Polymarket past-results API, so PnL is
  honest.
- **live**: routes orders via `py-clob-client`. The `LiveTrader` skeleton in
  `src/trading/live.py` initialises the CLOB client correctly; the
  `execute_buy` / `execute_sell` methods are left as `NotImplementedError`
  so that "accidentally trading real money" is impossible until you
  consciously fill them in.

## Storage

Single SQLite file at `data/cryptopoly.db`. Two tables:

- `trades` — every buy, with outcome / pnl / exit_reason once resolved.
- `portfolio_snapshots` — periodic balance / total_pnl points for the
  equity curve.

No firehose / signal table — your C++ strategy is the only thing that
knows what it's "thinking", and it can log whatever it wants via
`cp::emit(cp::Log{...})`.
