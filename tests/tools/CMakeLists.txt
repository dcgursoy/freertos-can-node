# The generated CAN codec as a table (can_db_table.h; can_db_table.c is generated with the codec
# by tools/gen_can_db.py). Used by can_db_cli and by tests/unit/test_can_db.c, on the host and
# on the target.
add_library(fcn_can_db_table STATIC can_db_table.c)
target_include_directories(fcn_can_db_table PUBLIC "${CMAKE_CURRENT_SOURCE_DIR}")
target_link_libraries(fcn_can_db_table PUBLIC fcn_can_db)
fcn_target_defaults(fcn_can_db_table NO_COVERAGE)

# Everything below runs on the host only.
if(NOT FCN_PLATFORM STREQUAL "posix")
    return()
endif()

# Small command-line programs that expose library functions to the Python tests, so that an
# independent Python implementation can be compared with the C code on many inputs.
add_executable(can_bits_cli can_bits_cli.c)
target_link_libraries(can_bits_cli PRIVATE fcn_can)
set_target_properties(can_bits_cli PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(can_bits_cli NO_COVERAGE)

add_executable(can_db_cli can_db_cli.c)
target_link_libraries(can_db_cli PRIVATE fcn_can_db_table)
set_target_properties(can_db_cli PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(can_db_cli NO_COVERAGE)

add_executable(e2e_cli e2e_cli.c)
target_link_libraries(e2e_cli PRIVATE fcn_e2e)
set_target_properties(e2e_cli PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(e2e_cli NO_COVERAGE)

# lib/image: packs images and validates files, for tests/python/test_image.py.
add_executable(image_cli image_cli.c)
target_link_libraries(image_cli PRIVATE fcn_image)
set_target_properties(image_cli PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(image_cli NO_COVERAGE)

# The test payloads (payload.c): stand-ins for broken firmware that fcn_boot starts from an
# image, one that crashes at once (13) and one that ends as a watchdog reset (11).
foreach(kind crash watchdog)
    add_executable(fcn_payload_${kind} payload.c)
    target_link_libraries(fcn_payload_${kind} PRIVATE fcn_boot_host)
    set_target_properties(fcn_payload_${kind} PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
    fcn_target_defaults(fcn_payload_${kind} NO_COVERAGE)
endforeach()
target_compile_definitions(fcn_payload_crash PRIVATE PAYLOAD_KIND=1 _POSIX_C_SOURCE=200809L)
target_compile_definitions(fcn_payload_watchdog PRIVATE PAYLOAD_KIND=2 _POSIX_C_SOURCE=200809L)

# fcn_boot_taken: the bootloader (the same boot_main.c as fcn_boot) whose exec first has another
# process take the retained cell, as a program started on the cell at that moment can
# (boot_taken.c, by -Wl,--wrap=fexecve), for the failed exec of tests/system/test_boot.py whose
# hand-off cannot be taken back.
add_executable(fcn_boot_taken "${CMAKE_SOURCE_DIR}/platform/posix/boot_main.c" boot_taken.c)
target_compile_definitions(fcn_boot_taken PRIVATE _GNU_SOURCE FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_boot_taken PRIVATE fcn_boot_host fcn_build_id)
target_link_options(fcn_boot_taken PRIVATE -Wl,--wrap=fexecve)
set_target_properties(fcn_boot_taken PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(fcn_boot_taken NO_COVERAGE)

# fcn_boot_changed: the bootloader (the same boot_main.c as fcn_boot) whose jump first changes
# one byte of the flash file, as another process can between the validation and the copy
# (boot_changed.c, by -Wl,--wrap=memfd_create), for tests/python/test_boot_jump.py: the copy's
# digest no longer matches the header, and nothing is started.
add_executable(fcn_boot_changed "${CMAKE_SOURCE_DIR}/platform/posix/boot_main.c" boot_changed.c)
target_compile_definitions(fcn_boot_changed PRIVATE _GNU_SOURCE FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_boot_changed PRIVATE fcn_boot_host fcn_build_id)
target_link_options(fcn_boot_changed PRIVATE -Wl,--wrap=memfd_create)
set_target_properties(fcn_boot_changed PROPERTIES
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(fcn_boot_changed NO_COVERAGE)

# Everything below is a held program (fcn_boot_held, fcn_flash_held, fcn_node_held,
# fcn_payload_crash_held). The system tests run them from the release and asan builds only
# (scripts/test-system.sh, its first two runs: tests/system/test_boot.py and test_held_ends.py);
# the debug and coverage builds compile them, and nothing runs them there. A ThreadSanitizer
# build leaves them out, because it cannot run them: the holder of each is a process started
# with clone(CLONE_VM), and the runtime of gcc 13 intercepts clone() and sets the child up as
# the child of a fork (ForkChildAfter in its report's stack). That child shares the memory of
# the program, the runtime's state of the program's thread among it, and the runtime stops it
# ("ThreadSanitizer: CHECK failed: tsan_rtl.cpp:253"), so every test of a held program fails.
# The flags decide, not the preset's name, so that any build with -fsanitize=thread does this.
if(CMAKE_C_FLAGS MATCHES "(^| )-fsanitize=([^ ]*,)?thread(,| |$)")
    message(STATUS "tests/tools: a ThreadSanitizer build, so the held programs are left out")
    return()
endif()

# The held end (exit_held.c): linked into a program, it keeps the program's memory map and its
# descriptors of regular files alive after the program has ended, until the test lets it go,
# when the environment names the test's FIFO (FCN_HELD_EXIT); without that the program ends as
# the real one. An object library, so that the real programs' sources below are compiled exactly
# as for the real programs; every program that links it gets -Wl,--wrap=_exit with it, and
# held_files.c, which boot_held.c uses as well.
add_library(fcn_exit_held OBJECT exit_held.c held_files.c)
target_compile_definitions(fcn_exit_held PRIVATE _GNU_SOURCE)
target_link_options(fcn_exit_held INTERFACE -Wl,--wrap=_exit)
fcn_target_defaults(fcn_exit_held NO_COVERAGE)

# fcn_boot_held: the bootloader (the same boot_main.c as fcn_boot) whose exec keeps its old
# memory map and the open file descriptions it locked of the flash and the cell alive until the
# image has ended (boot_held.c, by -Wl,--wrap=fexecve), for tests/system/test_boot.py; and
# whose own ends are held ends, for tests/system/test_held_ends.py.
add_executable(fcn_boot_held "${CMAKE_SOURCE_DIR}/platform/posix/boot_main.c" boot_held.c)
target_compile_definitions(fcn_boot_held PRIVATE _GNU_SOURCE FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_boot_held PRIVATE fcn_boot_host fcn_build_id fcn_exit_held)
target_link_options(fcn_boot_held PRIVATE -Wl,--wrap=fexecve)
set_target_properties(fcn_boot_held PROPERTIES RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
fcn_target_defaults(fcn_boot_held NO_COVERAGE)

# The flash tool, the node and the crash payload with held ends, for
# tests/system/test_held_ends.py (docs/bug-log.md, 012): the sources, definitions and libraries
# of fcn_flash, fcn_node and fcn_payload_crash, and the held end.
add_executable(fcn_flash_held "${CMAKE_SOURCE_DIR}/platform/posix/flash_tool.c")
target_compile_definitions(fcn_flash_held PRIVATE _POSIX_C_SOURCE=200809L
                                                  FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_flash_held PRIVATE fcn_boot_host fcn_build_id fcn_exit_held)

add_executable(fcn_node_held "${CMAKE_SOURCE_DIR}/platform/posix/node_main.c")
target_compile_definitions(fcn_node_held PRIVATE _POSIX_C_SOURCE=200809L
                                                 FCN_VERSION="${PROJECT_VERSION}")
target_link_libraries(fcn_node_held PRIVATE fcn_app fcn_platform_posix fcn_node_stats_json
                                            fcn_build_id fcn_exit_held)

add_executable(fcn_payload_crash_held payload.c)
target_compile_definitions(fcn_payload_crash_held PRIVATE PAYLOAD_KIND=1 _POSIX_C_SOURCE=200809L)
target_link_libraries(fcn_payload_crash_held PRIVATE fcn_boot_host fcn_exit_held)

foreach(program fcn_flash_held fcn_node_held fcn_payload_crash_held)
    set_target_properties(${program} PROPERTIES
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/bin")
    fcn_target_defaults(${program} NO_COVERAGE)
endforeach()
