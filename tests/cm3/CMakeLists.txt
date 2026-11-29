# The cm3 build's test runtime and the runner's own tests (FCN_PLATFORM=cm3 only).
#
# fcn_cm3_unit_runtime is what a unit-test program needs to run on QEMU's mps2-an385: the
# vector table, the reset handler, the fault handlers and newlib's hooks (unit_runtime.c), the
# linker script (unit.ld) and newlib's semihosting library (rdimon), through which standard
# output and the exit status reach QEMU. fcn_add_unit_test() links it into every unit test. An
# object library, so that the vector table and the handlers are always linked, which an archive
# member nothing refers to would not be.
add_library(fcn_cm3_unit_runtime OBJECT unit_runtime.c)
fcn_target_defaults(fcn_cm3_unit_runtime NO_COVERAGE)
target_link_options(fcn_cm3_unit_runtime INTERFACE
    -nostartfiles --specs=rdimon.specs "-T${CMAKE_CURRENT_SOURCE_DIR}/unit.ld")
set_property(TARGET fcn_cm3_unit_runtime APPEND PROPERTY
    INTERFACE_LINK_DEPENDS "${CMAKE_CURRENT_SOURCE_DIR}/unit.ld")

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
