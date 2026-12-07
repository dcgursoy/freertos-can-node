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
#   fcn_cm3_link     the packets of UART1, the node's link to the host (cm3_link.c): no registers
#                    and no kernel, so that its unit test (tests/cm3/test_cm3_link.c) links it
#                    alone.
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
    cm3_text.c
    cm3_time.c
    cm3_uart.c
    cm3_validator.c
    cm3_wdg.c)
target_include_directories(fcn_cm3_board PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_link_libraries(fcn_cm3_board PUBLIC fcn_platform_common fcn_bootimg fcn_boot fcn_image
                                           fcn_flash fcn_log fcn_crc fcn_sha256)
fcn_target_defaults(fcn_cm3_board NO_COVERAGE)

add_library(fcn_cm3_link STATIC cm3_link.c)
target_include_directories(fcn_cm3_link PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_link_libraries(fcn_cm3_link PUBLIC fcn_can fcn_crc)
fcn_target_defaults(fcn_cm3_link NO_COVERAGE)

# The bootloader.
add_executable(fcn_boot_cm3 boot_main_cm3.c)
set_target_properties(fcn_boot_cm3 PROPERTIES SUFFIX ".elf")
target_compile_definitions(fcn_boot_cm3 PRIVATE FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_boot_cm3 PRIVATE fcn_cm3_startup fcn_cm3_board fcn_build_id)
target_link_options(fcn_boot_cm3 PRIVATE "-T${FCN_CM3_LD_DIR}/boot.ld"
                    "-Wl,-Map=$<TARGET_FILE_DIR:fcn_boot_cm3>/fcn_boot_cm3.map")
set_property(TARGET fcn_boot_cm3 APPEND PROPERTY LINK_DEPENDS "${FCN_CM3_LD_DIR}/boot.ld")
fcn_target_defaults(fcn_boot_cm3 NO_COVERAGE)

# The node's part of the platform, which needs the kernel (the bootloader links none of it): the
# log ring, the stack report, the kernel's hooks, the sensor front end and the CAN controller,
# lib/can's model (fcn_can), which writes its mirror with fcn_cm3_link's packets.
add_library(fcn_cm3_node STATIC
    cm3_can.c
    cm3_hooks.c
    cm3_log_ring.c
    cm3_sensor.c
    cm3_stack.c)
target_link_libraries(fcn_cm3_node PUBLIC fcn_cm3_board fcn_cm3_link freertos_kernel
                                          fcn_platform_common fcn_can fcn_crc fcn_ring fcn_bms)
fcn_target_defaults(fcn_cm3_node NO_COVERAGE)

# The node: one set of objects linked twice, for slot A (ld/image_a.ld) and for slot B
# (ld/image_b.ld), into <build>/node/fcn_node_cm3_<slot>.elf, and from each by objcopy the raw
# payload fcn_node_cm3_<slot>.bin that starts with the vector table: what fcn_tools.image packs
# for IMAGE_TARGET_MPS2_AN385 and the flash tool writes into a slot. The ELF never goes to QEMU
# (ld/image.ld). The linker script's ASSERTs fail the link of an image that does not fit its
# slot or whose RAM reaches into its stack.
add_library(fcn_node_cm3_objects OBJECT node_main_cm3.c)
target_compile_definitions(fcn_node_cm3_objects PRIVATE FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_node_cm3_objects PUBLIC fcn_app fcn_cm3_node fcn_cm3_board
                                                  fcn_build_id)
fcn_target_defaults(fcn_node_cm3_objects NO_COVERAGE)
foreach(slot a b)
    set(target fcn_node_cm3_${slot})
    add_executable(${target} $<TARGET_OBJECTS:fcn_node_cm3_objects>)
    # The application's archives and the platform's refer to each other (the application calls
    # plat_*, the platform's hooks and handlers call the kernel the application links): one
    # group, searched until nothing is left unresolved.
    target_link_libraries(${target} PRIVATE fcn_cm3_startup
        "-Wl,--start-group" fcn_app fcn_cm3_node fcn_cm3_board freertos_kernel "-Wl,--end-group"
        fcn_build_id)
    # fcn_txq_layout: read by the target tests only (node_main_cm3.c), kept by naming it.
    target_link_options(${target} PRIVATE "-T${FCN_CM3_LD_DIR}/image_${slot}.ld"
                        "-Wl,-Map=${CMAKE_BINARY_DIR}/node/${target}.map"
                        "-Wl,--undefined=fcn_txq_layout")
    set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS
                 "${FCN_CM3_LD_DIR}/image_${slot}.ld" "${FCN_CM3_LD_DIR}/image.ld")
    set_target_properties(${target} PROPERTIES
        SUFFIX ".elf"
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/node")
    add_custom_command(TARGET ${target} POST_BUILD
        COMMAND "${CMAKE_OBJCOPY}" -O binary $<TARGET_FILE:${target}>
                "${CMAKE_BINARY_DIR}/node/${target}.bin"
        COMMENT "Raw payload ${target}.bin"
        VERBATIM)
    fcn_target_defaults(${target} NO_COVERAGE)
endforeach()
