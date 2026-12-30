# The Analog mod's own decoder, unchanged, around our made-up air.
set(CMAKE_RUNTIME_OUTPUT_DIRECTORY ${CMAKE_BINARY_DIR}/bin/analog)
set(dirs ${CMAKE_SOURCE_DIR} native ${TGEMU_ANALOG} ${TGEMU_ANALOG}/view ${TGEMU_PLATFORM}/device/sdk ${TGEMU_PLATFORM}/device/lib/ui
         ${TGEMU_PLATFORM}/device/runtime/common)
set(host TG_HOST CVBS_OUT_YUV)

# What the picture is made with, built as the mod's own tests build it: no fused multiply-adds, so that it rounds as on the goggles.
# Its radio.c, screen.c and trim.c talk to the goggles' hardware: native/ stands in for them.
# The fork (cast, iqcap, Audience) and upstream's tree do not have the same files or calls: TGEMU_ANALOG_UPSTREAM tells them apart.
foreach(name fm_cvbs_demod picture iqlp offset follow mrc4 pair settings hud cast iqcap grain logstamp)
  if(EXISTS ${TGEMU_ANALOG}/view/${name}.c)
    list(APPEND view ${TGEMU_ANALOG}/view/${name}.c)
  endif()
endforeach()
if(NOT EXISTS ${TGEMU_ANALOG}/view/iqcap.c)
  list(APPEND host TGEMU_ANALOG_UPSTREAM)
endif()
add_library(analog_view OBJECT ${view})
target_compile_options(analog_view PRIVATE -O3 -ffp-contract=off -w)

add_library(analog_air OBJECT native/air.c native/sender.c native/walls.c native/stubs.c ${CMAKE_SOURCE_DIR}/camera/geo.c)
target_compile_options(analog_air PRIVATE -O3 -ffast-math -Wno-unused-function)
target_link_libraries(analog_air PRIVATE ours OpenMP::OpenMP_C)

add_executable(analog_live native/live.c)
add_executable(analog_bench native/bench.c)
foreach(name analog_live analog_bench)
  target_compile_options(${name} PRIVATE -O3 -ffp-contract=off -Wno-unused-function)
  target_link_libraries(${name} PRIVATE ours analog_view analog_air OpenMP::OpenMP_C ${CMAKE_DL_LIBS})
endforeach()

add_executable(analog_scene native/scene.c native/walls.c ${CMAKE_SOURCE_DIR}/camera/geo.c)
target_compile_options(analog_scene PRIVATE -O3 -ffast-math -Wno-unused-function)
target_link_libraries(analog_scene PRIVATE ours OpenMP::OpenMP_C)
foreach(name analog_view analog_air analog_live analog_bench analog_scene)
  target_include_directories(${name} PRIVATE ${dirs})
  target_compile_definitions(${name} PRIVATE ${host})
endforeach()
