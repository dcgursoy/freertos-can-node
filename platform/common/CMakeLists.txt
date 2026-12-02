# What the platforms share (pure C11, no host header, no allocation): built by both, the host and
# the cm3 build, and held to lib/'s rules (the coverage gate of scripts/coverage.sh, the MISRA
# addon of scripts/static-analysis.sh in both of its modes). Each module is the one
# implementation of rules that would otherwise be written twice:
#   retained_cell.{c,h}  the retained-RAM cell: judge, seal, the open sequence, the hand-off
#   boot_common.{c,h}    the bootloader's configuration, hand-off and log lines
#   sensor_model.{c,h}   the measurement front end's model values
#   time_extend.{c,h}    a 32-bit hardware counter extended to 64 bits (the Cortex-M3's time base)
#   flash_table.h        the numbers of the flash layout and their checks (no code)
#   build_id.h           the build id of the source tree (the fcn_build_id target, at the top)
# Their unit tests are in tests/unit (test_retained_cell, test_boot_common, test_sensor_model,
# test_time_extend), run on the host and on the Cortex-M3 in QEMU.
add_library(fcn_platform_common STATIC
    boot_common.c
    retained_cell.c
    sensor_model.c
    time_extend.c)
target_include_directories(fcn_platform_common PUBLIC
    "${CMAKE_CURRENT_SOURCE_DIR}"
    "${CMAKE_SOURCE_DIR}/platform/include")
target_link_libraries(fcn_platform_common PUBLIC fcn_boot fcn_image fcn_log fcn_crc fcn_bms
                                                 fcn_flash)
fcn_target_defaults(fcn_platform_common)
