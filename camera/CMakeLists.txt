add_executable(camera camera.c world.c geo.c)
target_link_libraries(camera ours OpenMP::OpenMP_C)
target_compile_options(camera PRIVATE -O3 -ffast-math -fno-finite-math-only)
