#include "logger.hpp"

namespace LogMe {
    Logger::Logger(std::string filename) {
        file_.open(filename, std::ios::out | std::ios::app);
    }

    void Logger::set_debug_level(Level level) {
        debug_level_ = level;
    }

    void Logger::write(std::string msg) {
        file_ << "[" << to_string(this->debug_level_) << "] ";
        file_ << msg << '\n';
    }

    std::string to_string(Level level) { //Mettre un optional
        if (level == PARAMS)
            return "PARAMS";
        return "";
    }
}