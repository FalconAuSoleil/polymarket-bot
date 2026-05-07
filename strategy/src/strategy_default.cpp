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
#include <iostream>
#include <sstream>
#include <cmath>

#include "logger.hpp"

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

        // A FAIRE: un tick_count qui permet de recalculer la volatilite que toutes les minutes
        const cp::MarketSnap* btc_15m = market_btc_15m(t);
        if (btc_15m)
        {
            const cp::PriceSnap* price_snap_btc_15m = get_price_snap(t, btc_15m);
            if (!price_snap_btc_15m) return;
            std::pair<bool, bool> bump = big_bump(*price_snap_btc_15m, *btc_15m);
            const cp::OpenPosition* position = get_position(t, *btc_15m);
        
            if (bump.first && bump.second && !position) {
                cp::emit(cp::Buy{
                    .condition_id = btc_15m->condition_id,
                    .side         = get_side(*btc_15m),                 // or "DOWN"
                    .limit_price  = 0.85,   // cap on fill
                    .size_usd     = 1.0,
                    .reason       = "big bump time",
                });
                // NOTE: Utiliser la volatilite que quand elle est diff de 0 (remplissage du buffer)
            }

            if (position) {
                if (reverse_limit(position, *btc_15m)) {
                    double best_bid;
                    if (position->side == "UP") {
                        best_bid = btc_15m->best_bid_up;
                    }
                    else {
                        best_bid = btc_15m->best_bid_down;
                    }

                    cp::emit(cp::Sell{
                    .trade_id    = position->trade_id,
                    .limit_price = best_bid * 0.98,  // 2% slip
                    .reason      = "loosed ",
                    });
                }
            }
        }
    }

    void on_shutdown() override {
        std::cerr << "[strategy] shutting down after "
                  << tick_count_ << " ticks\n";
    }

    const cp::MarketSnap* market_btc_15m(const cp::Tick& t) {
        // Donne le marche 5m actuelle
        const cp::MarketSnap* btc_15m = nullptr;
        for (const auto& market : t.markets) {
            if (market.asset != "BTC")            continue;
            if (market.interval_sec != 900)       continue;
            if (!market.accepting_orders)         continue;
            if (market.best_ask_up <= 0.0)        continue;
            if (!btc_15m ||
                market.time_remaining_sec < btc_15m->time_remaining_sec) {
                btc_15m = &market;
            }
        }
        return btc_15m;
    }

    void check_bet_or_unbet(const cp::MarketSnap* market) {
        if (market) {
            const cp::PriceSnap* price_snap_market = get_price_snap(t, market);
            if (!price_snap_market) return;
            std::pair<bool, bool> bump = big_bump(*price_snap_btc_15m, *market);
            const cp::OpenPosition* position = get_position(t, *market);
        
            if (bump.first && bump.second && !position) {
                cp::emit(cp::Buy{
                    .condition_id = market->condition_id,
                    .side         = get_side(*market),                 // or "DOWN"
                    .limit_price  = 0.85,   // cap on fill
                    .size_usd     = 1.0,
                    .reason       = "big bump time",
                });
                // NOTE: Utiliser la volatilite que quand elle est diff de 0 (remplissage du buffer)
            }

            if (position) {
                if (reverse_limit(position, *market)) {
                    double best_bid;
                    if (position->side == "UP") {
                        best_bid = market->best_bid_up;
                    }
                    else {
                        best_bid = market->best_bid_down;
                    }

                    cp::emit(cp::Sell{
                    .trade_id    = position->trade_id,
                    .limit_price = best_bid * 0.98,  // 2% slip
                    .reason      = "loosed ",
                    });
                }
            }
        }
    }


    const cp::PriceSnap* get_price_snap(const cp::Tick& t, const cp::MarketSnap* cible_market) {
        for (const cp::PriceSnap& price_snap : t.prices) {
            if (price_snap.asset == cible_market->asset) {
                return &price_snap;
            }
        }
        return nullptr;
    }
    
    std::string get_side(const cp::MarketSnap market) {
        if (market.best_ask_up >= 0.50) {
            return "UP";
        }
        return "DOWN";
    }

    const cp::OpenPosition* get_position(const cp::Tick& t, const cp::MarketSnap cible_market) {
        for (const cp::OpenPosition& pos : t.portfolio.open_positions) {
            if (pos.asset == cible_market.asset) {
                return &pos;
            }
        }
        return nullptr;
    }

    bool reverse_limit(const cp::OpenPosition* p, const cp::MarketSnap market) {
        if (p->side == "DOWN" && market.best_ask_up >= 0.50) {
            return true;
        }
        if (p->side == "UP" && market.best_ask_down >= 0.50) {
            return true;
        }
        return false;
    }

    std::pair<bool, bool> big_bump(const cp::PriceSnap& price_snap, const cp::MarketSnap& market) {
        // True si y'a eu un enorne bump dans la derniere seconde
        auto hist = price_snap.history;
        if (hist.size() < 2)
            return {false, true};  // buffer pas encore rempli
        double Pnow = hist[hist.size() - 1].second;
        double Pprev = hist[hist.size() - 2].second;

        bool change_side = true;
        if ((market.best_ask_up >= 0.50 && Pnow < Pprev) || (market.best_ask_down >= 0.50 && Pnow > Pprev)) {
            change_side = false;
        }

        double var = std::abs(std::log(Pnow/Pprev));

        double vol = volatility(price_snap);
        if (vol == 0) 
            return std::pair<bool, bool>{false, change_side};

        if (var >= 2.5 * vol) // A FIX ABSOLUMENT CAR LE 2o EST HARCODE COMME un 2o
        {
            LogMe::Logger log{"log.txt"};
            log.set_debug_level(LogMe::Level::PARAMS);
            log.write(std::to_string(vol));

            return std::pair<bool, bool>{true, change_side};
        }
            
        return std::pair<bool, bool>{false, change_side};
    }

    double volatility(const cp::PriceSnap& price_snap) {
        // Renvoie la volatilite en second (o_sec) des 60 derniers min
        // A FAIRE: Garman-Klass pour avoir le meilleur stride
        const size_t stride = 30;    // 1 sample tous les 10s → réduit le bruit 

        // Calcul des rendements
        std::vector<double> r;

        for (size_t i = stride; i < price_snap.history.size(); i += stride) {
            double p1 = price_snap.history[i].second;
            double p0 = price_snap.history[i - stride].second;
            if (p0 > 0) 
                r.emplace_back(std::log(p1 / p0));
        }
        if (r.size() < 2)
            return 0; // ATTENTION: Ca peut etre dangereux
        // Calcul de l'écart-type des rendements
        double v = 0;
        for (double ri : r) {
            v += ri * ri; // suppr de la moyenne
        }
        v = v / (r.size() - 1);
        double o_sec = std::sqrt(v) / std::sqrt(stride);

        return o_sec;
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
