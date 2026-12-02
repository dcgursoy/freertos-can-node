# freertos-can-node: FreeRTOS telemetry node on CAN with fail-safe A/B firmware update.
#
# Targets are grouped by how portable they are:
#   lib/             pure C11, no OS, no malloc: unit-tested on the host, reused on the MCU
#   platform/common/ pure C11 too: what the platform layers share (the retained cell, the
#                    bootloader's common part, the sensor model, the flash table, the build id)
#   platform/posix/  the host simulation layer under the FreeRTOS POSIX port
#   app/             the FreeRTOS application (tasks and their IPC)
#   tests/           Unity unit tests and platform self-tests, run by CTest
#
# FCN_PLATFORM picks what the build is for:
#   posix  the Linux host (the default): everything above.
#   cm3    the Cortex-M3 of QEMU's mps2-an385, with cmake/toolchain-arm-none-eabi.cmake (the
#          cm3 preset). lib/'s unit tests run in QEMU through CTest (tests/cm3 holds their
#          runtime); platform/cm3 is the board layer and the bootloader (fcn_boot_cm3.elf); the
#          kernel and app/ are compiled as libraries, and nothing links the node yet.
cmake_minimum_required(VERSION 3.25)
project(freertos_can_node VERSION 0.1.0 LANGUAGES C)

# Project targets are strict C11 (set per target in cmake/FcnHelpers.cmake). Third-party code
# keeps the compiler's default dialect: the POSIX port relies on GNU extensions.
set(CMAKE_EXPORT_COMPILE_COMMANDS ON)

option(FCN_WERROR "Treat warnings in project code as errors" ON)
option(FCN_SANITIZE "Build everything with AddressSanitizer and UndefinedBehaviorSanitizer" OFF)
option(FCN_COVERAGE "Instrument project code (not tests, not third-party) for gcov" OFF)
set(FCN_PLATFORM posix CACHE STRING "What to build for: posix (the host) or cm3 (QEMU's mps2-an385)")
set_property(CACHE FCN_PLATFORM PROPERTY STRINGS posix cm3)
if(FCN_PLATFORM STREQUAL "posix")
    if(CMAKE_CROSSCOMPILING)
        message(FATAL_ERROR "FCN_PLATFORM=posix is the host build, but a cross toolchain was given")
    endif()
    set(_fcn_freertos_port GCC_POSIX)
elseif(FCN_PLATFORM STREQUAL "cm3")
    if(NOT CMAKE_CROSSCOMPILING OR NOT CMAKE_SYSTEM_PROCESSOR STREQUAL "arm")
        message(FATAL_ERROR "FCN_PLATFORM=cm3 needs cmake/toolchain-arm-none-eabi.cmake "
                            "(the cm3 preset)")
    endif()
    if(FCN_SANITIZE OR FCN_COVERAGE)
        message(FATAL_ERROR "FCN_SANITIZE and FCN_COVERAGE are options of the host build")
    endif()
    set(_fcn_freertos_port GCC_ARM_CM3)
else()
    message(FATAL_ERROR "FCN_PLATFORM is '${FCN_PLATFORM}'; it has to be posix or cm3")
endif()

if(NOT EXISTS "${CMAKE_SOURCE_DIR}/third_party/FreeRTOS-Kernel/tasks.c")
    message(FATAL_ERROR "The FreeRTOS-Kernel submodule is missing. Run: git submodule update --init")
endif()

include(cmake/FcnHelpers.cmake)

if(FCN_SANITIZE)
    # Sanitizers instrument every translation unit, the kernel included, so that a bad access
    # made through a kernel object is caught where it happens.
    add_compile_options(-fsanitize=address,undefined -fno-sanitize-recover=all
                        -fno-omit-frame-pointer)
    add_link_options(-fsanitize=address,undefined)
endif()

# ---------------------------------------------------------------- portable modules
add_subdirectory(lib)
add_subdirectory(platform/common)

# The build id of the source tree (platform/common/build_id.h: the commit and, for a tree with
# uncommitted changes, a hash of those changes), for the programs that report it: on the host
# the node, the bootloader, the flash tool and plat_selftest. It is written into a C file on
# every build, not when CMake configures, so that a binary built after a commit or an edit
# carries it (cmake/FcnBuildId.cmake); the file is only rewritten when the id changed, so an
# unchanged tree does not relink. The generated file lives in the build tree, outside the
# analysed sources. Both platforms build it, so that it compiles for the target as well.
set(_fcn_build_id_c "${CMAKE_CURRENT_BINARY_DIR}/fcn_build_id.c")
add_custom_target(fcn_build_id_source
    COMMAND "${CMAKE_COMMAND}" "-DSOURCE_DIR=${CMAKE_SOURCE_DIR}" "-DOUTPUT=${_fcn_build_id_c}"
            -P "${CMAKE_SOURCE_DIR}/cmake/FcnBuildId.cmake"
    BYPRODUCTS "${_fcn_build_id_c}"
    COMMENT "Build id of the source tree"
    VERBATIM)
add_library(fcn_build_id STATIC "${_fcn_build_id_c}")
add_dependencies(fcn_build_id fcn_build_id_source)
target_include_directories(fcn_build_id PUBLIC "${CMAKE_SOURCE_DIR}/platform/common")
fcn_target_defaults(fcn_build_id NO_COVERAGE)

# ---------------------------------------------------------------- FreeRTOS kernel
# The kernel's own CMake consumes a target named freertos_config that carries FreeRTOSConfig.h:
# config/<platform>/FreeRTOSConfig.h, which includes the settings both platforms share from
# config/common. These directories hold project code and are ordinary include directories on
# purpose: marked SYSTEM, their headers would be exempt from the warning set and from clang-tidy
# in every project file that includes them. tests/headers compiles each of them on its own as
# well.
add_library(freertos_config INTERFACE)
target_include_directories(freertos_config INTERFACE
    "${CMAKE_SOURCE_DIR}/config/${FCN_PLATFORM}"
    "${CMAKE_SOURCE_DIR}/config/common"
    "${CMAKE_SOURCE_DIR}/platform/include") # FreeRTOSConfig.h includes platform.h
# The port follows from the platform. A plain variable, not a cache entry, so that a build tree
# configured before cannot keep a port that is not its platform's.
set(FREERTOS_PORT ${_fcn_freertos_port})
set(FREERTOS_HEAP 4 CACHE STRING "FreeRTOS heap implementation")
add_subdirectory(third_party/FreeRTOS-Kernel EXCLUDE_FROM_ALL)

# The kernel is third-party code: it is compiled with its own defaults, not with the project's
# warning set, and its headers are seen as system headers by project code.
get_target_property(_fcn_kernel_inc freertos_kernel_include INTERFACE_INCLUDE_DIRECTORIES)
set_target_properties(freertos_kernel_include PROPERTIES
    INTERFACE_SYSTEM_INCLUDE_DIRECTORIES "${_fcn_kernel_inc}")
get_target_property(_fcn_port_inc freertos_kernel_port_headers INTERFACE_INCLUDE_DIRECTORIES)
set_target_properties(freertos_kernel_port_headers PROPERTIES
    INTERFACE_SYSTEM_INCLUDE_DIRECTORIES "${_fcn_port_inc}")

add_subdirectory(app)
if(FCN_PLATFORM STREQUAL "posix")
    add_subdirectory(platform/posix)
else()
    # The target's platform layer: the board and the bootloader (platform/cm3). Nothing links
    # the kernel or the application yet (the node is M5). Both are built anyway, so that every
    # one of their objects compiles for the target: the application with the project's warnings
    # as errors, the kernel with its own flags.
    add_subdirectory(platform/cm3)
    add_custom_target(fcn_cm3_compile_check ALL)
    add_dependencies(fcn_cm3_compile_check freertos_kernel fcn_app)
endif()

# ---------------------------------------------------------------- tests
enable_testing()
add_library(unity STATIC third_party/Unity/src/unity.c)
target_include_directories(unity SYSTEM PUBLIC third_party/Unity/src)
target_compile_definitions(unity PUBLIC UNITY_INCLUDE_DOUBLE UNITY_SUPPORT_64)
if(FCN_PLATFORM STREQUAL "posix")
    add_subdirectory(tests/headers)
    add_subdirectory(tests/unit)
    add_subdirectory(tests/platform)
    add_subdirectory(tests/tools)
else()
    # The header checks, so that config/cm3/FreeRTOSConfig.h and the headers that include the
    # kernel's (plat_can.h) compile on their own under the CM3 port as well; the runtime the
    # unit tests run on in QEMU (tests/cm3), lib/'s unit tests but the ones that start threads,
    # and from tests/tools the generated codec's table that test_can_db needs.
    add_subdirectory(tests/headers)
    add_subdirectory(tests/cm3)
    add_subdirectory(tests/unit)
    add_subdirectory(tests/tools)
endif()
