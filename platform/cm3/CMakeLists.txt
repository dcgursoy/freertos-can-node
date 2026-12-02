# The platform layer of the Cortex-M3 of QEMU's mps2-an385 (FCN_PLATFORM=cm3 only).
#
#   fcn_cm3_startup  the vector table, the reset handler and the exception entry (cm3_startup.c),
#                    and newlib's _sbrk() (cm3_syscalls.c): an object library, so that the table
#                    is always linked, which an archive member nothing refers to would not be,
#                    and so that _sbrk() is defined when newlib's own archive asks for it, after
#                    the project's archives have been searched.
#   fcn_cm3_board    the board: time base, UARTs, the polled log sink, the retained cell, resets
#                    and faults, watchdog, flash with its write guard, the bootloader's validator
#                    and the switch to an image.
#   fcn_boot_cm3     the bootloader (boot_main_cm3.c) at 0x0, linked with ld/boot.ld: the program
#                    QEMU loads with -kernel. Its ELF is fcn_boot_cm3.elf.
#
# Programs link with -nostartfiles: cm3_startup.c is the start code, and there is nothing to
# construct. ld/memory.ld is INCLUDEd by every script, found through -L.
set(FCN_CM3_LD_DIR "${CMAKE_CURRENT_SOURCE_DIR}/ld" CACHE INTERNAL "platform/cm3's linker scripts")

add_library(fcn_cm3_startup OBJECT cm3_startup.c cm3_syscalls.c)
target_include_directories(fcn_cm3_startup PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}"
                                                  "${CMAKE_SOURCE_DIR}/platform/include")
fcn_target_defaults(fcn_cm3_startup NO_COVERAGE)
target_link_options(fcn_cm3_startup INTERFACE -nostartfiles "-L${FCN_CM3_LD_DIR}")
set_property(TARGET fcn_cm3_startup APPEND PROPERTY
    INTERFACE_LINK_DEPENDS "${FCN_CM3_LD_DIR}/memory.ld")

add_library(fcn_cm3_board STATIC
    cm3_flash.c
    cm3_jump.c
    cm3_log.c
    cm3_reset.c
    cm3_retained.c
    cm3_time.c
    cm3_uart.c
    cm3_validator.c
    cm3_wdg.c)
target_include_directories(fcn_cm3_board PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_link_libraries(fcn_cm3_board PUBLIC fcn_platform_common fcn_bootimg fcn_boot fcn_image
                                           fcn_flash fcn_log fcn_crc fcn_sha256)
fcn_target_defaults(fcn_cm3_board NO_COVERAGE)

# The bootloader.
add_executable(fcn_boot_cm3 boot_main_cm3.c)
set_target_properties(fcn_boot_cm3 PROPERTIES SUFFIX ".elf")
target_compile_definitions(fcn_boot_cm3 PRIVATE FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_boot_cm3 PRIVATE fcn_cm3_startup fcn_cm3_board fcn_build_id)
target_link_options(fcn_boot_cm3 PRIVATE "-T${FCN_CM3_LD_DIR}/boot.ld"
                    "-Wl,-Map=$<TARGET_FILE_DIR:fcn_boot_cm3>/fcn_boot_cm3.map")
set_property(TARGET fcn_boot_cm3 APPEND PROPERTY LINK_DEPENDS "${FCN_CM3_LD_DIR}/boot.ld")
fcn_target_defaults(fcn_boot_cm3 NO_COVERAGE)
