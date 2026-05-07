// Wire protocol shared with src/strategy/protocol.py.
//
// Transport: NDJSON over stdin (Python → us) and stdout (us → Python).
// One JSON object per line, no embedded newlines, UTF-8.
//
// Each tick MUST end with a `tick_done` line — the Python side blocks
// reading until it sees one.

#pragma once

#include <nlohmann/json.hpp>
#include <optional>
#include <string>
#include <variant>
#include <vector>

namespace cp {

using json = nlohmann::json;

constexpr int PROTOCOL_VERSION = 1;

// ---------------------------------------------------------------- inbound
struct PriceSnap {
    std::string asset;
    double      binance       = 0.0;
    double      binance_ts    = 0.0;
    double      chainlink     = 0.0;
    double      chainlink_ts  = 0.0;
    double      oracle_age_sec = 0.0;     // seconds since last on-chain update
    double      binance_chainlink_spread_bps = 0.0;  // (binance-chainlink)/chainlink * 10000
    // (timestamp, price) pairs over the last 60 minutes, sampled at 1Hz.
    // Oldest first. Empty until the buffer fills.
    std::vector<std::pair<double, double>> history;
};

struct MarketSnap {
    std::string condition_id;
    std::string asset;
    std::string slug;
    int         interval_sec      = 300;
    double      reference_price   = 0.0;
    double      time_remaining_sec = 0.0;
    double      start_time        = 0.0;
    double      end_time          = 0.0;
    bool        accepting_orders  = false;
    std::string token_id_up;
    std::string token_id_down;
    double      best_bid_up = 0.0, best_ask_up = 0.0;
    double      best_bid_down = 0.0, best_ask_down = 0.0;
    double      depth_bid_up = 0.0, depth_ask_up = 0.0;
    double      depth_bid_down = 0.0, depth_ask_down = 0.0;
    double      mid_up = 0.5;
    double      spread_up = 1.0, spread_down = 1.0;
    double      tick_size = 0.01;
    bool        neg_risk = false;
};

struct OpenPosition {
    long long   trade_id = 0;
    std::string asset;
    std::string condition_id;
    std::string slug;
    std::string side;        // "UP" or "DOWN"
    double      entry_price = 0.0;
    double      size_usd    = 0.0;
    double      shares      = 0.0;
    double      market_end_time    = 0.0;
    double      time_remaining_sec = 0.0;
};

struct PortfolioSnap {
    std::string mode;
    double balance         = 0.0;
    double initial_balance = 0.0;
    double total_pnl       = 0.0;
    double daily_pnl       = 0.0;
    int    wins = 0, losses = 0;
    double win_rate_pct = 0.0;
    int    open_count = 0;
    double capital_at_risk = 0.0;
    std::vector<OpenPosition> open_positions;
};

struct Tick {
    double                      ts = 0.0;
    std::vector<PriceSnap>      prices;
    std::vector<MarketSnap>     markets;
    PortfolioSnap               portfolio;
};

struct Hello {
    int                      protocol_version = PROTOCOL_VERSION;
    std::vector<std::string> assets;
    std::string              mode;
};

// Tagged union of inbound messages. `Shutdown` arrives last.
struct Shutdown {};
struct Unknown { std::string type; };

using Inbound = std::variant<Hello, Tick, Shutdown, Unknown>;

Inbound parse_inbound(const json& j);

// ---------------------------------------------------------------- outbound
struct Buy {
    std::string condition_id;
    std::string side;            // "UP" or "DOWN"
    double      limit_price = 0.0;
    double      size_usd    = 0.0;
    std::string reason;
};

struct Sell {
    long long   trade_id = 0;
    double      limit_price = 0.0;
    std::string reason;
};

struct Log {
    std::string level;           // "debug" | "info" | "warning" | "error"
    std::string message;
};

// Write one outbound message; flushes stdout.
void emit(const Buy&  b);
void emit(const Sell& s);
void emit(const Log&  l);
void emit_tick_done();           // sentinel — call exactly once per tick

}   // namespace cp
