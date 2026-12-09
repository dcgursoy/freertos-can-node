#!/usr/bin/env bash
# Build the cm3 preset and run its tests on the Cortex-M3 of QEMU's mps2-an385.
#   scripts/test-target.sh               # build, then every test labelled cm3
#   scripts/test-target.sh --build-only  # build only (warnings are errors, as in every preset)
#
# The tests:
#  1. in parallel, through CTest: lib/'s unit tests (every tests/unit program but the ones that
#     start threads) and the board layer's (tests/cm3: the write guard, the checks before the
#     jump, the watchdog's start, the packets of UART1's link), each run in QEMU by
#     tools/cm3_run.py, and the planted defects of tests/cm3, which pass only if the runner
#     reports each defect with its function and file:line;
#  2. serially, through pytest (marker "target", tests/target): the link contract of the ELF
#     files, the slot each built payload is linked for and the flasher's step linked_slot on the
#     node (fcn_tools.image.linked_slot()), and the boot scenarios, the bootloader starting the
#     test payloads of tests/cm3/payload from flash files made by the host's flash tool (built
#     here from the release preset, the flash tool only), and the bootloader's answer to a failed
#     check before the jump, with the fault-injection bootloaders of tests/cm3 (<build>/test-boot),
#     and the FreeRTOS self-test (tests/cm3/rtos_selftest.c: time across a wrap, critical
#     sections, the log ring, also with a task and an interrupt against each other, the high-water
#     mark, each fatal path sending what the ring held before its FATAL line, each fatal reason
#     read by the next start), the CAN controller's own test (tests/cm3/can_selftest.c, lib/can's
#     model in the guest's interrupts: bus order, the refusal at 8 outstanding frames, the abort
#     mark and an abort of frames the model holds, invalid frames, TIMER1's one-shots in a row,
#     the UART1 mirror, the simulation's commands and their bounded queue, bus off and its
#     restart, 72 state changes with 8 frames outstanding, no acknowledgement, the link's
#     epoch: a lone delimiter, then ONLINE repeated on the shared TIMER1 one-shot; a full ring
#     sent by cm3_can_flush_bounded(), the reset report's polled flush, with the transmit
#     interrupt off), UART1 as a TCP client of a listener on the host
#     (tests/target/test_qemu_cm3.py: QEMU connects as it starts, and does not start without the
#     listener), UART1's receive side (tests/target/test_link_cm3.py: the epoch, node A's ONLINE
#     answered by SYNC and everything before it dropped; node A answering pings and UDS requests
#     from a tester on a UDP bus through the bridge, so reception, ISO-TP and UDS on the target,
#     with 50 timed 22 FD 00 round trips printed, never asserted; an ECUReset answered with 51 01,
#     whose new start answers none of the pings the bridge read before its ONLINE; an ECUReset while
#     the host reads nothing, whose reset report cuts what the full ring holds at its bound, so that
#     the reset's cause stays REQUESTED; then the packets the test writes to it over its own
#     listener counted and their frames delivered, the bad blocks, echoes and frames no bus
#     carries as bad, and SIMs among frames answered with SIM_DONEs;
#     tests/target/test_link_clear_order_cm3.py: each start synced first, a variant
#     of node A built in tests/cm3 (<build>/test-node) that clears the receive flag after its reads
#     stalls the link, node A does not), node A on a UDP bus through the CAN bridge
#     (tests/target/test_bridged_telemetry_cm3.py: its telemetry read off the bus is UART1's stream,
#     none lost across a pause of the bridge's reader), an update over that bus
#     (tests/target/test_update_cm3.py: the host's flasher with --slow-link downloads node B into
#     slot B, the ECUReset starts it as the trial, which is confirmed (by the flasher's routine or
#     its own window), the next power-on starts it confirmed; the transfer's inbound byte rate
#     printed, never asserted; an image that does not validate refused at the check routine, the
#     node staying on slot A; a trial on a bus nobody acknowledges confirmed only once it is
#     heard again; a trial with an injected bus off confirmed by its own window, the bus off
#     counted against it), bus faults on node A through the bridge's sim port
#     (tests/target/test_bus_cm3.py: the host's bus faults with the host's client, and a fault held
#     through a reset of the node), the harness's repeat of a bridged run after a host-load
#     watchdog start or after a flasher step failed by a stall of the host (checked with fakes in
#     tests/target/test_bridged_repeat_cm3.py), and the node scenarios (the node linked for slot A
#     and for slot B, <build>/node: node A adopted for 40 s across the tick wrap, its CAN frames
#     read back from the UART1 mirror and decoded with the DBC and E2E, its stacks read by the node
#     and from the stopped guest; node B staged and confirmed; a faulting trial rolled back behind
#     node A). Serially, because QEMU runs without -icount: a loaded host can let a watchdog expire
#     (the tests say "host load?" when one does unexpectedly).
#
# Reports in <build>/test-results/: ctest-cm3.xml and pytest-target.xml (JUnit); per unit-test
# program the QEMU command line, the program's output and the runner's report in cm3-runs/; per
# boot or node scenario the UART0 log and the UART1 file (the node's CAN mirror) of every QEMU run
# in target-logs/<test>/, with the bridge's counters (canbridge.json) for a run on a bus, the
# flasher's report (flash_report.json) and the inbound rate (inbound_rate.json) for the update
# over it (and the flash files, if the test failed).
#
# Without the cross toolchain, newlib for it or QEMU the script says so and exits 0; with
# FCN_REQUIRE_TARGET=1 (CI's target job) it fails instead. The same holds for pytest and the
# project's Python environment (scripts/setup-python.sh), which part 2 needs.
#
# QEMU is not cycle-accurate and runs as fast as the host lets it, so the tests' times say
# nothing about the target.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

build_only=0
case "${1:-}" in
"") ;;
--build-only) build_only=1 ;;
*)
    echo "usage: scripts/test-target.sh [--build-only]" >&2
    exit 2
    ;;
esac

fcn_target_tools_or_skip "target build and tests"

preset=cm3
dir="$FCN_BUILD_ROOT/$preset"
mkdir -p "$FCN_BUILD_ROOT"
echo "==> building preset '$preset' in $dir ($(arm-none-eabi-gcc --version | head -1))"
fcn_build "$preset"
[[ "$build_only" -eq 1 ]] && exit 0

echo "==> tests in QEMU ($(qemu-system-arm --version | head -1))"
rm -rf "$dir/test-results"
mkdir -p "$dir/test-results"
FCN_CM3_LOG_DIR="$dir/test-results/cm3-runs" \
    ctest --test-dir "$dir" -L cm3 --no-tests=error -j "$(nproc)" --output-on-failure \
    --output-junit "$dir/test-results/ctest-cm3.xml"

# Part 2: the pytest tests of tests/target. The tools of this checkout, not an installed copy.
python="$(fcn_python)"
# The flasher's tests import udsoncan and can-isotp (fcn_tools.diag), not only python-can.
if ! "$python" -c 'import pytest, can, udsoncan, isotp' >/dev/null 2>&1; then
    missing="pytest, python-can, udsoncan or can-isotp missing in $FCN_VENV"
    missing="$missing (run scripts/setup-python.sh)"
    if [[ "${FCN_REQUIRE_TARGET:-0}" == "1" ]]; then
        echo "target scenarios: $missing; FCN_REQUIRE_TARGET=1 makes that a failure" >&2
        exit 1
    fi
    echo "target scenarios: SKIPPED, $missing"
    exit 0
fi
echo "==> the flash tool of the release preset, for the scenarios' flash files"
release="$FCN_BUILD_ROOT/release"
mkdir -p "$release"
cmake --preset release -S "$FCN_ROOT" -B "$release" >"$release.configure.log" 2>&1 || {
    cat "$release.configure.log" >&2
    exit 1
}
cmake --build "$release" --target fcn_flash_program

echo "==> link contract, boot and node scenarios in QEMU (pytest -m target, serially)"
cd "$FCN_ROOT"
results="$dir/test-results"
PYTHONPATH="$FCN_ROOT/tools${PYTHONPATH:+:$PYTHONPATH}" \
    "$python" -m pytest tests/target -m target -o cache_dir="$results/.pytest_cache" \
    --junitxml="$results/pytest-target.xml" --artifacts "$results/target-logs"
