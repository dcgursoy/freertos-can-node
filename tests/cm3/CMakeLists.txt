# The cm3 build's test runtime and the runner's own tests (FCN_PLATFORM=cm3 only), and the test
# payloads that the bootloader starts from a slot (payload/).
#
# fcn_cm3_unit_runtime is what a unit-test program needs to run on QEMU's mps2-an385: the
# vector table, the reset handler, the fault handlers and newlib's hooks (unit_runtime.c), the
# linker script (unit.ld) and newlib's semihosting library (rdimon), through which standard
# output and the exit status reach QEMU. fcn_add_unit_test() links it into every unit test. An
# object library, so that the vector table and the handlers are always linked, which an archive
# member nothing refers to would not be.
add_subdirectory(payload)

# The header checks of tests/headers for the two headers of platform/cm3 that no .c file of
# their own includes first (the others are checked by their .c files): cm3-only, so here.
add_library(fcn_cm3_header_check OBJECT check_cm3_regs_h.c check_cm3_cpu_h.c)
target_include_directories(fcn_cm3_header_check PRIVATE "${CMAKE_SOURCE_DIR}/platform/cm3")
fcn_target_defaults(fcn_cm3_header_check NO_COVERAGE)
add_custom_target(fcn_cm3_header_check_all ALL DEPENDS $<TARGET_OBJECTS:fcn_cm3_header_check>)

add_library(fcn_cm3_unit_runtime OBJECT unit_runtime.c)
fcn_target_defaults(fcn_cm3_unit_runtime NO_COVERAGE)
target_link_options(fcn_cm3_unit_runtime INTERFACE
    -nostartfiles --specs=rdimon.specs "-T${CMAKE_CURRENT_SOURCE_DIR}/unit.ld")
set_property(TARGET fcn_cm3_unit_runtime APPEND PROPERTY
    INTERFACE_LINK_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/unit.ld")

# The board layer's checks that only the target has, in QEMU over the real device (the NOR model
# on the PSRAM at 0x21000000): the bootloader's write guard, and its checks before the jump
# (a to e of bootimg_entry.h) on the path boot_main_cm3.c takes. And the watchdog's start
# over QEMU's CMSDK watchdog: the image's first start takes the bootloader's arming over, a
# second one changes nothing.
fcn_add_unit_test(test_cm3_write_guard SOURCES test_cm3_write_guard.c LIBS fcn_cm3_board)
fcn_add_unit_test(test_cm3_jump_checks SOURCES test_cm3_jump_checks.c LIBS fcn_cm3_board)
fcn_add_unit_test(test_cm3_wdg SOURCES test_cm3_wdg.c LIBS fcn_cm3_board)

# The packets of UART1, the node's link to the host (platform/cm3/cm3_link.c): the encoder and the
# decoder against the table of vectors in test_cm3_link.c, which
# tests/python/test_canlink_vectors.py reads as well, the fixed lengths, the resynchronisation
# after a cut packet and the epoch gate.
fcn_add_unit_test(test_cm3_link SOURCES test_cm3_link.c LIBS fcn_cm3_link)

# The fault-injection bootloaders of the target tests (tests/target/test_boot_cm3.py): fcn_boot_cm3
# built with one fault each (boot_main_cm3.c, FAULT INJECTION), so that a test reaches the
# bootloader's own response to a failed check before the jump (step 7 of docs/target.md's Boot
# and jump: a trial resets with IMAGE_FAULT, a confirmed image halts), which the real one never
# meets:
#   no_select_table  select's vector-table step lets every table pass (cm3_validator.c), so an
#                    image linked for the other slot gets past select and only check d stops it;
#   slot_write       after select, a program into the selected slot through the device lib/boot
#                    was given, which the write guard must refuse and check e must then answer.
# <build>/test-boot/fcn_boot_cm3_fault_<fault>.elf, linked as the bootloader is (ld/boot.ld). The
# no_select_table program compiles cm3_validator.c itself, with the fault: the linker then never
# takes fcn_cm3_board's copy, as an archive member is linked only for a symbol that nothing
# before it defines.
foreach(fault no_select_table slot_write)
    string(TOUPPER "${fault}" fault_macro)
    set(target fcn_boot_cm3_fault_${fault})
    add_executable(${target} "${CMAKE_SOURCE_DIR}/platform/cm3/boot_main_cm3.c")
    if(fault STREQUAL "no_select_table")
        target_sources(${target} PRIVATE "${CMAKE_SOURCE_DIR}/platform/cm3/cm3_validator.c")
    endif()
    target_compile_definitions(${target} PRIVATE FCN_VERSION="${PROJECT_VERSION}"
                                                 FCN_CM3_FAULT_${fault_macro})
    target_link_libraries(${target} PRIVATE fcn_cm3_startup fcn_cm3_board fcn_build_id)
    target_link_options(${target} PRIVATE "-T${FCN_CM3_LD_DIR}/boot.ld")
    set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS "${FCN_CM3_LD_DIR}/boot.ld")
    set_target_properties(${target} PROPERTIES
        SUFFIX ".elf"
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/test-boot")
    fcn_target_defaults(${target} NO_COVERAGE)
endforeach()

# The node with a fault in UART1's receive interrupt, for tests/target/test_link_clear_order_cm3.py:
# FCN_CM3_FAULT_RX_CLEAR_LATE (platform/cm3/cm3_can.c, UART1_RX_Handler) clears INTSTATUS.RX
# after the loop that reads DATA instead of before it, the order the handler's rule forbids, so
# that the test shows the stall the rule prevents. Node A otherwise: the node's own objects, linked
# for slot A as the node is (platform/cm3/CMakeLists.txt), with cm3_can.c compiled here with the
# fault, so the linker never takes fcn_cm3_node's copy (an archive member is linked only for a
# symbol that nothing before it defines) and the shipped node is not changed by a byte.
# <build>/test-node/fcn_node_cm3_fault_rx_clear_late_a.elf, and its raw payload .bin.
set(target fcn_node_cm3_fault_rx_clear_late_a)
add_executable(${target} $<TARGET_OBJECTS:fcn_node_cm3_objects>
                         "${CMAKE_SOURCE_DIR}/platform/cm3/cm3_can.c")
target_compile_definitions(${target} PRIVATE FCN_CM3_FAULT_RX_CLEAR_LATE)
target_link_libraries(${target} PRIVATE fcn_cm3_startup
    "-Wl,--start-group" fcn_app fcn_cm3_node fcn_cm3_board freertos_kernel "-Wl,--end-group"
    fcn_build_id)
target_link_options(${target} PRIVATE "-T${FCN_CM3_LD_DIR}/image_a.ld"
                    "-Wl,-Map=${CMAKE_BINARY_DIR}/test-node/${target}.map"
                    "-Wl,--undefined=fcn_txq_layout")
set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS
             "${FCN_CM3_LD_DIR}/image_a.ld" "${FCN_CM3_LD_DIR}/image.ld")
set_target_properties(${target} PROPERTIES
    SUFFIX ".elf"
    RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/test-node")
add_custom_command(TARGET ${target} POST_BUILD
    COMMAND "${CMAKE_OBJCOPY}" -O binary $<TARGET_FILE:${target}>
            "${CMAKE_BINARY_DIR}/test-node/${target}.bin"
    COMMENT "Raw payload ${target}.bin"
    VERBATIM)
fcn_target_defaults(${target} NO_COVERAGE)

# The FreeRTOS self-test (rtos_selftest.c) and the CAN stand-in's own test (can_selftest.c): the
# node's platform layer under the kernel, at 0x0 in place of the bootloader (ld/boot.ld), which
# QEMU loads with -kernel; run by tests/target/test_rtos_selftest_cm3.py and
# test_can_standin_cm3.py. <build>/test-boot/fcn_<name>_cm3.elf. The kernel and the node's
# platform are one group: the hooks call the kernel, the kernel the hooks. The self-test defines
# its own IRQ31_Handler and TIMER1_Handler and never calls plat_can_* or cm3_can_*, so the
# stand-in (cm3_can.o, which defines both handlers too) is linked only into the CAN test: an
# archive member is linked only for a symbol that nothing before it defines.
foreach(name rtos_selftest can_selftest)
    set(target fcn_${name}_cm3)
    add_executable(${target} ${name}.c)
    target_link_libraries(${target} PRIVATE fcn_cm3_startup
        "-Wl,--start-group" fcn_cm3_node fcn_cm3_board freertos_kernel "-Wl,--end-group")
    target_link_options(${target} PRIVATE "-T${FCN_CM3_LD_DIR}/boot.ld"
                        "-Wl,-Map=${CMAKE_BINARY_DIR}/test-boot/${target}.map")
    set_property(TARGET ${target} APPEND PROPERTY LINK_DEPENDS "${FCN_CM3_LD_DIR}/boot.ld")
    set_target_properties(${target} PROPERTIES
        SUFFIX ".elf"
        RUNTIME_OUTPUT_DIRECTORY "${CMAKE_BINARY_DIR}/test-boot")
    fcn_target_defaults(${target} NO_COVERAGE)
endforeach()

# Planted defects (planted.c), three tests each, because one test cannot check both the report
# and the status: CTest ignores the exit status of a test with PASS_REGULAR_EXPRESSION.
#   cm3_planted_<defect>         the report: passes only if tools/cm3_run.py reports the defect
#                                as the regular expression says, with the function and
#                                file:line where that is the point, and its verdict line.
#   cm3_planted_<defect>_fails   the status as CTest sees it for every unit test (the runner
#                                as the emulator, the program's status passed through): it must
#                                be a failure (WILL_FAIL). Without it, a runner that printed the
#                                right report and exited 0 would pass every unit test that
#                                faults or hangs.
#   cm3_planted_<defect>_status  the exact status and how the run ended (--expect-status with
#                                --expect-verdict): 70 for a fault, 124 for a hang, 134 for a
#                                lockup.
# "[^\n]" keeps a match on one line.
set(_fcn_where "[^\n]*planted\\.c:[0-9]+")
set(_fcn_planted_divide_by_zero
    "FATAL UsageFault[^\n]*DIVBYZERO.*pc 0x[0-9a-f]+: plant_divide_by_zero at ${_fcn_where}.*FAILED: fault")
set(_fcn_planted_bus_fault
    "FATAL BusFault[^\n]*PRECISERR[^\n]*BFAR 0x60000000.*pc 0x[0-9a-f]+: plant_bus_fault at ${_fcn_where}.*FAILED: fault")
set(_fcn_planted_stack_overflow
    "FATAL MemManage[^\n]*MSTKERR.*STACK OVERFLOW.*return address above the guard 0x[0-9a-f]+: plant_stack_overflow at ${_fcn_where}.*FAILED: fault")
set(_fcn_planted_hang
    "TIMEOUT after [0-9]+ s: pc 0x[0-9a-f]+: plant_hang at ${_fcn_where}.*FAILED: timeout")
set(_fcn_planted_lockup "LOCKUP.*FAILED: lockup, status 134")
# How each defect must end, as --expect-verdict and --expect-status name it.
set(_fcn_end_divide_by_zero fault 70)
set(_fcn_end_bus_fault fault 70)
set(_fcn_end_stack_overflow fault 70)
set(_fcn_end_hang timeout 124)
set(_fcn_end_lockup lockup 134)
foreach(defect divide_by_zero bus_fault stack_overflow hang lockup exit_status_3)
    add_executable(planted_${defect} planted.c)
    target_compile_definitions(planted_${defect} PRIVATE PLANT_${defect})
    target_link_libraries(planted_${defect} PRIVATE fcn_cm3_unit_runtime)
    fcn_target_defaults(planted_${defect} NO_COVERAGE)
    if(NOT defect STREQUAL "exit_status_3")
        list(GET _fcn_end_${defect} 0 verdict)
        list(GET _fcn_end_${defect} 1 status)
        add_test(NAME cm3_planted_${defect} COMMAND planted_${defect})
        set_tests_properties(cm3_planted_${defect} PROPERTIES
            PASS_REGULAR_EXPRESSION "${_fcn_planted_${defect}}")
        # The same command line as CTest's emulator gives every unit test, with a log of its
        # own (the report test runs the same program at the same time).
        add_test(NAME cm3_planted_${defect}_fails
                 COMMAND ${CMAKE_CROSSCOMPILING_EMULATOR} --log-suffix .fails
                         $<TARGET_FILE:planted_${defect}>)
        set_tests_properties(cm3_planted_${defect}_fails PROPERTIES WILL_FAIL TRUE)
        add_test(NAME cm3_planted_${defect}_status
                 COMMAND ${CMAKE_CROSSCOMPILING_EMULATOR}
                         --expect-status ${status} --expect-verdict ${verdict}
                         $<TARGET_FILE:planted_${defect}>)
        set_tests_properties(cm3_planted_${defect} cm3_planted_${defect}_fails
                             cm3_planted_${defect}_status PROPERTIES
            LABELS "cm3;planted" TIMEOUT 60)
    endif()
endforeach()
# The hang has to end well inside CTest's timeout, at the runner's.
set_tests_properties(cm3_planted_hang cm3_planted_hang_fails cm3_planted_hang_status
                     PROPERTIES ENVIRONMENT "FCN_CM3_TIMEOUT=5")

# The runner's exit status: a program that returns 3 is a failing test to CTest, and the
# status that reaches CTest is that 3.
add_test(NAME cm3_runner_fails_a_program_that_returns_3 COMMAND planted_exit_status_3)
set_tests_properties(cm3_runner_fails_a_program_that_returns_3 PROPERTIES
    LABELS "cm3;planted" TIMEOUT 60 WILL_FAIL TRUE)
add_test(NAME cm3_runner_passes_status_3_through
         COMMAND ${CMAKE_CROSSCOMPILING_EMULATOR} --expect-status 3
                 $<TARGET_FILE:planted_exit_status_3>)
set_tests_properties(cm3_runner_passes_status_3_through PROPERTIES
    LABELS "cm3;planted" TIMEOUT 60)
