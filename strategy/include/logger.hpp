#pragma once

#include <fstream>
#include <string>

namespace LogMe {
    enum Level {
        PARAMS,
    };

    class Logger {
    public:
        Logger(std::string filename);
        ~Logger() = default;

        void operator=(const Logger&) = delete;

        void set_debug_level(Level level);
        void write(std::string msg);

    private:
        Level debug_level_ = PARAMS;
        std::ofstream file_;
    };

    std::string to_string(Level level); 
};