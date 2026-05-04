// Strategy interface. Implement Strategy::on_tick() in your own .cpp.
//
// `on_tick` is called once per Python tick (~every STRATEGY_TICK_INTERVAL_SEC
// seconds, default 2s). Between calls the process keeps running, so you can
// keep arbitrary rolling state in the Strategy instance — moving averages,
// rolling windows, regime flags, anything.
//
// To emit decisions from inside `on_tick`, call cp::emit(...) with one of
// the structs declared in protocol.hpp. After on_tick returns, the runtime
// writes a `tick_done` sentinel and waits for the next tick.

#pragma once

#include "protocol.hpp"

namespace cp {

class Strategy {
public:
    virtual ~Strategy() = default;

    // Called once at startup with the configured assets and trading mode.
    virtual void on_hello(const Hello& /*hello*/) {}

    // Called once per tick. Emit Buy/Sell/Log messages by calling
    // cp::emit(...). DO NOT emit tick_done — the runtime does it for you.
    virtual void on_tick(const Tick& tick) = 0;

    // Optional: called once before the process exits. Flush any state
    // you care about here (logs, files, etc.).
    virtual void on_shutdown() {}
};

// The user must define this in exactly ONE translation unit. The default
// implementation lives in src/strategy_default.cpp — replace it with your
// own, or add new .cpp files alongside and have one of them define the
// factory.
Strategy& get_strategy();

}   // namespace cp
