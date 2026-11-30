# Sourced by the other scripts; not meant to be run.
#
# Environment:
#   FCN_BUILD_ROOT  directory with one build tree per CMake preset   (default: <repo>/build)
#   FCN_VENV        Python virtual environment                       (default: <repo>/.venv)
#
# On Windows with WSL, point both at the Linux filesystem (for example ~/fcn-build and
# ~/.venvs/fcn): building on the Windows drive is slow and, under OneDrive, noisy.
set -euo pipefail

FCN_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FCN_BUILD_ROOT="${FCN_BUILD_ROOT:-$FCN_ROOT/build}"
FCN_VENV="${FCN_VENV:-$FCN_ROOT/.venv}"
export FCN_ROOT FCN_BUILD_ROOT FCN_VENV

# Keep Python bytecode out of the source tree.
export PYTHONPYCACHEPREFIX="${PYTHONPYCACHEPREFIX:-$FCN_BUILD_ROOT/pycache}"

# Directories that hold project C code (third_party/ is never analysed or reformatted, and
# scripts/selftest/ holds code that is wrong on purpose).
FCN_CODE_DIRS=(lib app platform tests config)

fcn_python() {
    if [[ -x "$FCN_VENV/bin/python" ]]; then
        echo "$FCN_VENV/bin/python"
    else
        echo "python3"
    fi
}

# Directories whose C code only the cm3 build compiles. The host build's compile database has
# to hold every C file outside them, the cm3 build's every C file inside them
# (scripts/static-analysis.sh checks both), so that between the two every file is analysed.
FCN_CM3_ONLY_DIRS=(tests/cm3 config/cm3 platform/cm3)

# Directories whose C code both builds compile and that the cm3 build has to hold as well: the
# platform code both platforms share (pure C11, no host header). scripts/static-analysis.sh
# checks the cm3 build's compile database for every C file of them too, and that their files
# include no header but the C library's and the project's own.
FCN_BOTH_PLATFORM_DIRS=(platform/common)

# The cm3 build and its tests in QEMU need a cross toolchain, newlib for it and QEMU, which a
# host-only machine may not have. fcn_target_tools_or_skip <what> [<tool>...] returns if every
# one is there (by default all of them; a caller that runs no program on the target names the
# tools it needs, and newlib is checked whenever arm-none-eabi-gcc is one). Otherwise it names
# what is missing and ends the calling script: with status 1 when FCN_REQUIRE_TARGET=1 (CI's
# target job, where a missing tool is a broken runner), and with status 0, saying that <what>
# was skipped, when it is not set.
fcn_target_tools_or_skip() {
    local what="$1"
    shift
    local tools=("$@")
    [[ ${#tools[@]} -gt 0 ]] ||
        tools=(arm-none-eabi-gcc arm-none-eabi-addr2line qemu-system-arm python3)
    local missing=()
    local tool
    for tool in "${tools[@]}"; do
        command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
    done
    # newlib-nano and its semihosting library (Ubuntu: libnewlib-arm-none-eabi, which
    # gcc-arm-none-eabi only recommends).
    if command -v arm-none-eabi-gcc >/dev/null 2>&1; then
        local rdimon
        rdimon="$(arm-none-eabi-gcc -mcpu=cortex-m3 -mthumb -print-file-name=librdimon_nano.a)"
        [[ -f "$rdimon" ]] || missing+=("newlib for arm-none-eabi (librdimon_nano.a)")
    fi
    [[ ${#missing[@]} -eq 0 ]] && return 0
    if [[ "${FCN_REQUIRE_TARGET:-0}" == "1" ]]; then
        echo "$what: missing: ${missing[*]} (FCN_REQUIRE_TARGET=1 makes that a failure)" >&2
        exit 1
    fi
    echo "$what: SKIPPED, missing: ${missing[*]} (set FCN_REQUIRE_TARGET=1 to fail instead)"
    exit 0
}

# Configure (if needed) and build one preset into $FCN_BUILD_ROOT/<preset>.
fcn_build() {
    local preset="$1"
    local dir="$FCN_BUILD_ROOT/$preset"
    cmake --preset "$preset" -S "$FCN_ROOT" -B "$dir" >"$dir.configure.log" 2>&1 || {
        cat "$dir.configure.log" >&2
        return 1
    }
    cmake --build "$dir"
}

fcn_project_sources() {
    local dirs=()
    local d
    for d in "${FCN_CODE_DIRS[@]}"; do
        [[ -d "$FCN_ROOT/$d" ]] && dirs+=("$FCN_ROOT/$d")
    done
    find "${dirs[@]}" -type f \( -name '*.c' -o -name '*.h' \) | sort
}
