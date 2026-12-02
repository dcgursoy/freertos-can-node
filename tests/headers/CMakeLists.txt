# Header checks: every header that project code is written against has to compile on its
# own, with the project's warning set, as the first thing a translation unit includes.
#
# One object file per header proves that. It matters most for the headers that are otherwise
# only ever reached through another one: FreeRTOSConfig.h is included by the kernel's
# FreeRTOS.h, and platform.h by FreeRTOSConfig.h, so in every other translation unit the
# compiler and clang-tidy first meet them from inside a third-party header. Here they are
# project code like any other: compiled with -Werror, and analysed by scripts/static-analysis.sh
# through the compile database.
#
# Both platforms build these checks: the host with config/posix and the POSIX port, the cm3
# build with config/cm3 and the ARM_CM3 port (static-analysis.sh --target cm3 analyses them
# there). FreeRTOSConfig.h, and plat_can.h, which includes the kernel's FreeRTOS.h, are
# different code under each. The headers of platform/common are checked as well: both platforms
# compile them.
add_library(fcn_header_check OBJECT
    check_boot_common_h.c
    check_build_id_h.c
    check_flash_table_h.c
    check_freertos_config_h.c
    check_plat_can_h.c
    check_plat_flash_h.c
    check_plat_retained_h.c
    check_plat_sensor_h.c
    check_plat_wdg_h.c
    check_platform_h.c
    check_retained_cell_h.c
    check_sensor_model_h.c
    check_time_extend_h.c)
# For the include directories only: an object library is never linked.
target_link_libraries(fcn_header_check PRIVATE freertos_config freertos_kernel fcn_can fcn_bms
                                               fcn_flash fcn_platform_common)
fcn_target_defaults(fcn_header_check NO_COVERAGE)

# An object library that nothing links is not built by default; this makes it part of "all".
add_custom_target(fcn_header_check_all ALL DEPENDS $<TARGET_OBJECTS:fcn_header_check>)
