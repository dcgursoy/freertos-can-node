#!/usr/bin/env bash
# Build the cm3 preset and run its tests on the Cortex-M3 of QEMU's mps2-an385.
#   scripts/test-target.sh               # build, then every test labelled cm3
#   scripts/test-target.sh --build-only  # build only (warnings are errors, as in every preset)
#
# The tests: lib/'s unit tests (every tests/unit program but the ones that start threads), each
# run in QEMU by tools/cm3_run.py, and the planted defects of tests/cm3, which pass only if the
# runner reports each defect with its function and file:line.
#
# Reports: <build>/test-results/ctest-cm3.xml (JUnit), and per program the QEMU command line,
# the program's output and the runner's report in <build>/test-results/cm3-runs/.
#
# Without the cross toolchain, newlib for it or QEMU the script says so and exits 0; with
# FCN_REQUIRE_TARGET=1 (CI's target job) it fails instead.
#
# The tests run in parallel. QEMU is not cycle-accurate and runs as fast as the host lets it,
# so their times say nothing about the target.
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
