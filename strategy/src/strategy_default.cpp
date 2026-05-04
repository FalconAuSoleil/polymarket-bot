// Example strategy — replace this file with your own logic.
//
// What it does:
//   - Tracks every tick across the lifetime of the process (counter +
//     rolling 1-minute Binance price window per asset).
//   - Logs a one-line summary every ~10 ticks so you can see info coming in.
//   - NEVER buys, NEVER sells. The framework is fully wired; the brain is up
//     to you.
//
// Where to add your logic:
//   - Look at `Tick` in include/protocol.hpp — it carries everything you
//     need: Binance + Chainlink prices per asset, every active Polymarket
//     Up/Down market with full orderbook, your portfolio + open positions.
//   - To bet, call `cp::emit(cp::Buy{...})`.
//   - To sell early, call `cp::emit(cp::Sell{trade_id, limit_price, reason})`.
//   - To log to the Python logger, call `cp::emit(cp::Log{"info", "..."})`
//     or just `std::cerr << "..." << '\n';`.

#include "strategy.hpp"

#include <chrono>
#include <deque>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <unordered_map>

namespace {

struct Window {
    // Rolling (timestamp, price) over the last 60 seconds — example of state
    // that survives across ticks.
    std::deque<std::pair<double, double>> samples;

    void push(double ts, double price) {
        samples.emplace_back(ts, price);
        const double cutoff = ts - 60.0;
        while (!samples.empty() && samples.front().first < cutoff)
            samples.pop_front();
    }

    bool empty() const { return samples.empty(); }

    double mean() const {
        if (samples.empty()) return 0.0;
        double s = 0.0;
        for (auto& p : samples) s += p.second;
        return s / static_cast<double>(samples.size());
    }
};

class DefaultStrategy final : public cp::Strategy {
public:
    void on_hello(const cp::Hello& h) override {
        std::ostringstream os;
        os << "hello received | mode=" << h.mode
           << " | protocol=" << h.protocol_version
           << " | assets=";
        for (size_t i = 0; i < h.assets.size(); ++i) {
            if (i) os << ',';
            os << h.assets[i];
        }
        cp::emit(cp::Log{"info", os.str()});
    }

    void on_tick(const cp::Tick& t) override {
        ++tick_count_;

        // Update rolling 60s window per asset using Binance trade prices.
        for (const auto& p : t.prices) {
            if (p.binance > 0.0)
                windows_[p.asset].push(t.ts, p.binance);
        }

        // Periodic heartbeat so you can watch the data flow in.
        if (tick_count_ % 10 == 1) {
            std::ostringstream os;
            os << "tick #" << tick_count_
               << " | markets=" << t.markets.size()
               << " | open=" << t.portfolio.open_count
               << " | balance=$" << std::fixed << std::setprecision(2)
                                  << t.portfolio.balance;
            for (const auto& p : t.prices) {
                const auto& w = windows_[p.asset];
                os << " | " << p.asset
                   << "=" << std::setprecision(2) << p.binance
                   << " (avg60s=" << w.mean() << ")"
                   << " oracle_age=" << std::setprecision(1) << p.oracle_age_sec << "s";
            }
            cp::emit(cp::Log{"info", os.str()});
        }

        // Decision: never bet, never sell. This is where YOU plug in your
        // logic. To approve a bet you would do:
        //
        //     cp::emit(cp::Buy{
        //         .condition_id = market.condition_id,
        //         .side         = "UP",                 // or "DOWN"
        //         .limit_price  = market.best_ask_up,   // cap on fill
        //         .size_usd     = 5.0,
        //         .reason       = "edge=0.07 momentum",
        //     });
        //
        // To close a position early:
        //
        //     cp::emit(cp::Sell{
        //         .trade_id    = pos.trade_id,
        //         .limit_price = market.best_bid_up * 0.98,  // 2% slip
        //         .reason      = "take profit",
        //     });
    }

    void on_shutdown() override {
        std::cerr << "[strategy] shutting down after "
                  << tick_count_ << " ticks\n";
    }

private:
    std::uint64_t                          tick_count_ = 0;
    std::unordered_map<std::string, Window> windows_;
};

DefaultStrategy g_strategy;

}   // anon namespace

namespace cp {
Strategy& get_strategy() { return g_strategy; }
}
