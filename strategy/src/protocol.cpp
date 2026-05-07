#include "protocol.hpp"

#include <iostream>
#include <variant>

namespace cp {

namespace {
template <typename T>
T jget(const json& j, const char* key, T fallback = T{}) {
    if (!j.contains(key) || j.at(key).is_null()) return fallback;
    try { return j.at(key).get<T>(); } catch (...) { return fallback; }
}

PriceSnap parse_price(const std::string& asset, const json& j) {
    PriceSnap p;
    p.asset          = asset;
    p.binance        = jget<double>(j, "binance", 0.0);
    p.binance_ts     = jget<double>(j, "binance_ts", 0.0);
    p.chainlink      = jget<double>(j, "chainlink", 0.0);
    p.chainlink_ts   = jget<double>(j, "chainlink_ts", 0.0);
    if (j.contains("oracle_age_sec") && !j.at("oracle_age_sec").is_null()) {
        try { p.oracle_age_sec = j.at("oracle_age_sec").get<double>(); }
        catch (...) {}
    }
    p.binance_chainlink_spread_bps =
        jget<double>(j, "binance_chainlink_spread_bps", 0.0);
    if (j.contains("history") && j.at("history").is_array()) {
        const auto& arr = j.at("history");
        p.history.reserve(arr.size());
        for (const auto& e : arr) {
            if (e.is_array() && e.size() == 2) {
                try {
                    p.history.emplace_back(
                        e.at(0).get<double>(),
                        e.at(1).get<double>());
                } catch (...) {}
            }
        }
    }
    return p;
}

MarketSnap parse_market(const json& j) {
    MarketSnap m;
    m.condition_id       = jget<std::string>(j, "condition_id");
    m.asset              = jget<std::string>(j, "asset");
    m.slug               = jget<std::string>(j, "slug");
    m.interval_sec       = jget<int>(j, "interval_sec", 300);
    m.reference_price    = jget<double>(j, "reference_price", 0.0);
    m.time_remaining_sec = jget<double>(j, "time_remaining_sec", 0.0);
    m.start_time         = jget<double>(j, "start_time", 0.0);
    m.end_time           = jget<double>(j, "end_time", 0.0);
    m.accepting_orders   = jget<bool>(j, "accepting_orders", false);
    m.token_id_up        = jget<std::string>(j, "token_id_up");
    m.token_id_down      = jget<std::string>(j, "token_id_down");
    m.best_bid_up        = jget<double>(j, "best_bid_up");
    m.best_ask_up        = jget<double>(j, "best_ask_up");
    m.best_bid_down      = jget<double>(j, "best_bid_down");
    m.best_ask_down      = jget<double>(j, "best_ask_down");
    m.depth_bid_up       = jget<double>(j, "depth_bid_up");
    m.depth_ask_up       = jget<double>(j, "depth_ask_up");
    m.depth_bid_down     = jget<double>(j, "depth_bid_down");
    m.depth_ask_down     = jget<double>(j, "depth_ask_down");
    m.mid_up             = jget<double>(j, "mid_up", 0.5);
    m.spread_up          = jget<double>(j, "spread_up", 1.0);
    m.spread_down        = jget<double>(j, "spread_down", 1.0);
    m.tick_size          = jget<double>(j, "tick_size", 0.01);
    m.neg_risk           = jget<bool>(j, "neg_risk", false);
    return m;
}

OpenPosition parse_position(const json& j) {
    OpenPosition p;
    p.trade_id           = jget<long long>(j, "trade_id");
    p.asset              = jget<std::string>(j, "asset");
    p.condition_id       = jget<std::string>(j, "condition_id");
    p.slug               = jget<std::string>(j, "slug");
    p.side               = jget<std::string>(j, "side");
    p.entry_price        = jget<double>(j, "entry_price");
    p.size_usd           = jget<double>(j, "size_usd");
    p.shares             = jget<double>(j, "shares");
    p.market_end_time    = jget<double>(j, "market_end_time");
    p.time_remaining_sec = jget<double>(j, "time_remaining_sec");
    return p;
}

PortfolioSnap parse_portfolio(const json& j) {
    PortfolioSnap p;
    p.mode             = jget<std::string>(j, "mode");
    p.balance          = jget<double>(j, "balance");
    p.initial_balance  = jget<double>(j, "initial_balance");
    p.total_pnl        = jget<double>(j, "total_pnl");
    p.daily_pnl        = jget<double>(j, "daily_pnl");
    p.wins             = jget<int>(j, "wins");
    p.losses           = jget<int>(j, "losses");
    p.win_rate_pct     = jget<double>(j, "win_rate_pct");
    p.capital_at_risk  = jget<double>(j, "capital_at_risk");
    if (j.contains("open_positions") && j.at("open_positions").is_array()) {
        for (const auto& jp : j.at("open_positions"))
            p.open_positions.push_back(parse_position(jp));
    }
    p.open_count = static_cast<int>(p.open_positions.size());
    return p;
}
}   // anon namespace

Inbound parse_inbound(const json& j) {
    const std::string t = jget<std::string>(j, "type");
    if (t == "hello") {
        Hello h;
        h.protocol_version = jget<int>(j, "protocol_version", PROTOCOL_VERSION);
        h.mode             = jget<std::string>(j, "mode");
        if (j.contains("assets") && j.at("assets").is_array()) {
            for (const auto& a : j.at("assets")) h.assets.push_back(a.get<std::string>());
        }
        return h;
    }
    if (t == "tick") {
        Tick tk;
        tk.ts = jget<double>(j, "ts");
        if (j.contains("prices") && j.at("prices").is_object()) {
            for (auto it = j.at("prices").begin(); it != j.at("prices").end(); ++it) {
                tk.prices.push_back(parse_price(it.key(), it.value()));
            }
        }
        if (j.contains("markets") && j.at("markets").is_array()) {
            for (const auto& jm : j.at("markets"))
                tk.markets.push_back(parse_market(jm));
        }
        if (j.contains("portfolio"))
            tk.portfolio = parse_portfolio(j.at("portfolio"));
        return tk;
    }
    if (t == "shutdown") return Shutdown{};
    return Unknown{t};
}

// --------------------------------------------------------------- outbound
static void write_line(const json& j) {
    std::cout << j.dump() << '\n' << std::flush;
}

void emit(const Buy& b) {
    write_line(json{
        {"type",         "buy"},
        {"condition_id", b.condition_id},
        {"side",         b.side},
        {"limit_price",  b.limit_price},
        {"size_usd",     b.size_usd},
        {"reason",       b.reason},
    });
}

void emit(const Sell& s) {
    write_line(json{
        {"type",        "sell"},
        {"trade_id",    s.trade_id},
        {"limit_price", s.limit_price},
        {"reason",      s.reason},
    });
}

void emit(const Log& l) {
    write_line(json{
        {"type",    "log"},
        {"level",   l.level},
        {"message", l.message},
    });
}

void emit_tick_done() {
    write_line(json{{"type", "tick_done"}});
}

}   // namespace cp
