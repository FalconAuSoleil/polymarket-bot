cmake_minimum_required(VERSION 3.16)
project(cryptopoly_strategy CXX)

set(CMAKE_CXX_STANDARD 20)
set(CMAKE_CXX_STANDARD_REQUIRED ON)
set(CMAKE_CXX_EXTENSIONS OFF)

if(MSVC)
    add_compile_options(/W4 /permissive-)
else()
    add_compile_options(-Wall -Wextra -Wpedantic)
endif()

# Pull nlohmann/json automatically — no system install required.
include(FetchContent)
FetchContent_Declare(
    nlohmann_json
    GIT_REPOSITORY https://github.com/nlohmann/json.git
    GIT_TAG v3.11.3
    GIT_SHALLOW TRUE
)
FetchContent_MakeAvailable(nlohmann_json)

# Pick up every *.cpp under src/ so the user can drop in new strategy
# files without touching this CMakeLists.
file(GLOB STRATEGY_SOURCES CONFIGURE_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/src/*.cpp")

add_executable(cryptopoly_strategy ${STRATEGY_SOURCES})
target_include_directories(cryptopoly_strategy PRIVATE
    "${CMAKE_CURRENT_SOURCE_DIR}/include"
)
target_link_libraries(cryptopoly_strategy PRIVATE nlohmann_json::nlohmann_json)
