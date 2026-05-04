// Runtime entry point. Reads NDJSON from stdin, drives the user-supplied
// Strategy, writes NDJSON decisions to stdout. Use std::cerr freely for
// debug output — it is forwarded to the Python logger.

#include "protocol.hpp"
#include "strategy.hpp"

#include <iostream>
#include <string>
#include <variant>

int main() {
    // Make stdio fast and unbuffered enough for tight tick cycles.
    std::ios_base::sync_with_stdio(false);
    std::cin.tie(nullptr);

    cp::Strategy& strat = cp::get_strategy();

    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.empty()) continue;

        cp::json j;
        try {
            j = cp::json::parse(line);
        } catch (const std::exception& e) {
            std::cerr << "[strategy] bad JSON from python: " << e.what() << '\n';
            continue;
        }

        cp::Inbound msg;
        try {
            msg = cp::parse_inbound(j);
        } catch (const std::exception& e) {
            std::cerr << "[strategy] parse error: " << e.what() << '\n';
            continue;
        }

        if (std::holds_alternative<cp::Hello>(msg)) {
            strat.on_hello(std::get<cp::Hello>(msg));
            // No tick_done for hello — the python side doesn't wait on it.
            continue;
        }
        if (std::holds_alternative<cp::Shutdown>(msg)) {
            strat.on_shutdown();
            return 0;
        }
        if (std::holds_alternative<cp::Tick>(msg)) {
            try {
                strat.on_tick(std::get<cp::Tick>(msg));
            } catch (const std::exception& e) {
                std::cerr << "[strategy] on_tick threw: " << e.what() << '\n';
                cp::emit(cp::Log{"error", std::string("on_tick threw: ") + e.what()});
            }
            cp::emit_tick_done();
            continue;
        }
        // Unknown message — skip without sending tick_done (no-op for the loop).
        std::cerr << "[strategy] unknown message type: "
                  << std::get<cp::Unknown>(msg).type << '\n';
    }
    return 0;
}
