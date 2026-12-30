# Our own C, and the parts of the mods that run bare on a PC. ./tgemu setup calls this.
cmake_minimum_required(VERSION 3.28)
project(tgemu C)

set(TGEMU_PLATFORM "" CACHE PATH "TinkerGlass, the goggles' mod platform")
set(TGEMU_ANALOG "" CACHE PATH "the Analog mod")
option(TGEMU_NATIVE "make programs for this very processor" ON)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_EXTENSIONS ON)
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/bin)
if(NOT CMAKE_BUILD_TYPE)
  set(CMAKE_BUILD_TYPE Release)
endif()
set(CMAKE_C_FLAGS_RELEASE "-O2 -g")

find_program(CCACHE ccache)
if(CCACHE)
  set(CMAKE_C_COMPILER_LAUNCHER ${CCACHE})
endif()

add_compile_definitions(_GNU_SOURCE)
find_package(Threads REQUIRED)
find_package(OpenMP REQUIRED COMPONENTS C)
find_package(JPEG REQUIRED)

# our own code
add_library(ours INTERFACE)
target_compile_options(ours INTERFACE -Wall -Wextra $<$<BOOL:${TGEMU_NATIVE}>:-march=native>)
target_include_directories(ours INTERFACE ${CMAKE_SOURCE_DIR})
target_include_directories(ours SYSTEM INTERFACE ${CMAKE_SOURCE_DIR}/third_party/stb)
target_link_libraries(ours INTERFACE Threads::Threads m)

add_subdirectory(camera)
add_subdirectory(goggles)
if(TGEMU_PLATFORM)
  add_subdirectory(apps)
  if(TGEMU_ANALOG)
    add_subdirectory(analog)
  endif()
endif()
