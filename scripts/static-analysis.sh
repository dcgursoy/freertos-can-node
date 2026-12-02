#!/usr/bin/env bash
# Static analysis of the project's own C code. Third-party code is never analysed.
#
#   scripts/static-analysis.sh               # the host build: everything below
#   scripts/static-analysis.sh --format-only # just the formatting check
#   scripts/static-analysis.sh --target cm3  # the cm3 build (the Cortex-M3 target)
#
#   1. clang-format   all project sources match .clang-format
#   2. cppcheck       warning, style, performance and portability checks on all project code
#   3. cppcheck MISRA the MISRA C:2012 addon on lib/, app/ and platform/common/, the code that
#                     would ship on a microcontroller (with --target cm3, platform/cm3/ as
#                     well, the board layer the target ships); deviations are listed in
#                     config/misra-suppressions.txt and explained in docs/misra-deviations.md
#   4. clang-tidy     the checks in .clang-tidy and clang's own compiler warnings, as errors
#   5. self-test      a file of planted defects goes through the commands of steps 1 to 4;
#                     each analyser has to report the defect planted for it and to fail
#
# Between steps 1 and 2 the script also checks that every C file under the code directories
# belongs to a build target: a file that is not compiled is not analysed either; and that the
# code both platforms share (FCN_BOTH_PLATFORM_DIRS: platform/common) includes no host header.
#
# --target cm3 runs steps 2 to 5 on the compile database of the cm3 preset, as the code is
# built for the target: cppcheck with the type sizes of a 32-bit ARM (arm32-wchar_t4, the sizes
# arm-none-eabi-gcc has), the MISRA addon with the host's rules and deviations, clang-tidy with
# the target, the C library and the types the cross compiler has (filter_compile_db.py
# --cross). Formatting does not depend on the build and is checked by the host run only. Two
# checks are the target's own:
#   - newlib-nano's formats: no conversion that the target's C library lacks, in any file the
#     cm3 build compiles, as written and with each unit's macros expanded by gcc -E
#     (scripts/format_check_nano.py), with a planted file in the self-test;
#   - the C files of the directories only the cm3 build compiles (FCN_CM3_ONLY_DIRS), and of
#     those both builds share (FCN_BOTH_PLATFORM_DIRS), are in its database. The host run checks
#     every file but the cm3 build's own against the host's database.
# Without the cross toolchain, newlib for it, cppcheck or clang-tidy, --target cm3 says so and
# exits 0; with FCN_REQUIRE_TARGET=1 (CI's target job) it fails instead.
#
# Any finding fails the script. Reports are written to $FCN_BUILD_ROOT/analysis/ (the host)
# and $FCN_BUILD_ROOT/analysis-cm3/ (--target cm3).
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"

usage() {
    echo "usage: scripts/static-analysis.sh [--format-only | --target cm3]" >&2
    exit 2
}
platform=posix
format_only=0
case "${1:-}" in
"") ;;
--format-only) format_only=1 ;;
--target)
    [[ "${2:-}" == "cm3" && $# -eq 2 ]] || usage
    platform=cm3
    ;;
*) usage ;;
esac

if [[ "$platform" == "cm3" ]]; then
    fcn_target_tools_or_skip "static analysis: cm3" arm-none-eabi-gcc python3 cppcheck clang-tidy
    out="$FCN_BUILD_ROOT/analysis-cm3"
    preset=cm3
    # The type sizes of arm-none-eabi-gcc for the Cortex-M3: int, long and pointers 4 bytes,
    # wchar_t 4, plain char unsigned. cppcheck's platform file says the same.
    cppcheck_platform=arm32-wchar_t4
else
    out="$FCN_BUILD_ROOT/analysis"
    preset=debug
    cppcheck_platform=unix64
fi
mkdir -p "$out"
status=0

# ---------------------------------------------------------------- the analyser commands
# Each analyser is run through one function, used for the project and for the self-test alike.

run_clang_format() { # run_clang_format <log> <file>...
    local log="$1"
    shift
    clang-format --dry-run --Werror --style=file "$@" >"$log" 2>&1
}

cppcheck_common=(
    --std=c11 "--platform=$cppcheck_platform"
    --inline-suppr
    --suppress=missingIncludeSystem
    "--suppress=*:*/third_party/*"
    --error-exitcode=1
    --quiet
)

# missingInclude is enabled on purpose: cppcheck analyses a file whose project or kernel
# headers it cannot find without a word, and then knows none of their macros and types. With
# it, a compile database that lost its include directories is a finding, not a quiet pass.
run_cppcheck() { # run_cppcheck <compile db dir> <cppcheck build dir> <log>
    mkdir -p "$2"
    cppcheck --project="$1/compile_commands.json" --cppcheck-build-dir="$2" \
        --enable=warning,style,performance,portability,missingInclude \
        "${cppcheck_common[@]}" 2>"$3"
}

run_cppcheck_misra() { # run_cppcheck_misra <compile db dir> <cppcheck build dir> <log>
    mkdir -p "$2"
    # The addon reports through the 'style' severity, so that has to be enabled for it to speak.
    cppcheck --project="$1/compile_commands.json" --cppcheck-build-dir="$2" \
        --addon=misra --enable=style,missingInclude \
        --suppressions-list="$FCN_ROOT/config/misra-suppressions.txt" \
        "${cppcheck_common[@]}" 2>"$3"
}

show() { # show <log> <pattern> <max lines>: matching lines of a report, never a failure itself
    { grep -E "$2" "$1" || true; } | sort -u | head -n "$3" || true
}

units_of() { # units_of <compile db dir>: the source file of every entry, one per line
    python3 -c '
import json, sys
for entry in json.load(open(sys.argv[1])):
    print(entry["file"])
' "$1/compile_commands.json"
}

# One clang-tidy per source file, as many at a time as there are CPUs; each writes a report of
# its own, and the reports are joined in the order of the file names. clang-tidy runs every
# compile command the database has for the file it is given, so a file that is compiled more
# than once (with other definitions, as tests/cm3/planted.c is) is named once.
run_clang_tidy() { # run_clang_tidy <compile db dir> <log>
    local parts="$2.parts"
    local rc=0
    rm -rf "$parts"
    mkdir -p "$parts"
    units_of "$1" | sort -u | xargs -r -d '\n' -n 1 -P "$(nproc)" bash -c '
        report="$2/$(printf "%s" "$3" | tr / _).log"
        clang-tidy -p "$1" --quiet --extra-arg=-Wno-unknown-warning-option "$3" >"$report" 2>&1
    ' _ "$1" "$parts" || rc=1
    find "$parts" -name '*.log' -print0 | sort -z | xargs -r -0 cat >"$2"
    return "$rc"
}

# ---------------------------------------------------------------- 1. formatting
if [[ "$platform" == "posix" ]]; then
    echo "==> clang-format"
    mapfile -t files < <(fcn_project_sources)
    if run_clang_format "$out/clang-format.log" "${files[@]}"; then
        echo "    ${#files[@]} files formatted correctly"
    else
        show "$out/clang-format.log" 'error|warning' 40
        echo "    formatting differs: run scripts/format.sh"
        status=1
    fi
    [[ "$format_only" -eq 1 ]] && exit "$status"
fi

# The analysers read the compile commands of the preset's build, reduced to project sources:
# the debug build for the host, the cm3 build for the target.
if ! fcn_build "$preset" >"$out/build.log" 2>&1; then
    tail -n 40 "$out/build.log" >&2
    echo "static analysis: the $preset build failed, nothing was analysed (see $out/build.log)"
    exit 1
fi
full_db="$FCN_BUILD_ROOT/$preset/compile_commands.json"
filter="$FCN_ROOT/scripts/filter_compile_db.py"
# clang-tidy reads the cm3 build's commands as arm-none-eabi-gcc sees the code (--cross).
cross=()
[[ "$platform" == "cm3" ]] && cross=(--cross)
db_tidy="$out/db-tidy"   # all project code, as compiled (for clang-tidy)
db_all="$out/db-all"     # all project code, third-party headers visible to cppcheck
db_misra="$out/db-misra" # the code that ships: misra_dirs only
# The code that ships: lib/, app/ and the shared platform code; for the target its board layer
# as well (platform/cm3, which only the cm3 build compiles). Its MMIO and assembly are deviated
# file by file (config/misra-suppressions.txt).
misra_dirs=(lib app "${FCN_BOTH_PLATFORM_DIRS[@]}")
[[ "$platform" == "cm3" ]] && misra_dirs+=(platform/cm3)
python3 "$filter" "${cross[@]}" "$full_db" "$db_tidy" "$FCN_ROOT" "${FCN_CODE_DIRS[@]}"
python3 "$filter" --plain-includes "$full_db" "$db_all" "$FCN_ROOT" "${FCN_CODE_DIRS[@]}"
python3 "$filter" --plain-includes "$full_db" "$db_misra" "$FCN_ROOT" "${misra_dirs[@]}"

# A C file that no build target lists is not compiled and so reaches neither the compiler's
# warnings nor any analyser below. "All project code" has to mean every file in the tree. The
# files of FCN_CM3_ONLY_DIRS (tests/cm3, config/cm3, platform/cm3) only the cm3 build compiles:
# the host run checks every other file against the host's database, the cm3 run those against
# the cm3 build's, and the two runs together cover every C file.
cm3_only_prefixes="$(for d in "${FCN_CM3_ONLY_DIRS[@]}"; do echo "$FCN_ROOT/$d/"; done)"
cm3_prefixes="$(for d in "${FCN_CM3_ONLY_DIRS[@]}" "${FCN_BOTH_PLATFORM_DIRS[@]}"; do
    echo "$FCN_ROOT/$d/"
done)"
expected_units() { # the project's C files that this platform's database has to hold
    if [[ "$platform" == "cm3" ]]; then
        fcn_project_sources | grep '\.c$' | grep -F "$cm3_prefixes" || true
    else
        fcn_project_sources | grep '\.c$' | grep -v -F "$cm3_only_prefixes" || true
    fi
}
if [[ "$platform" == "cm3" ]]; then
    echo "==> every C file that the cm3 build has to compile is part of it" \
        "(${FCN_CM3_ONLY_DIRS[*]} ${FCN_BOTH_PLATFORM_DIRS[*]})"
else
    echo "==> every C file is part of the build (but ${FCN_CM3_ONLY_DIRS[*]}: --target cm3)"
fi
mapfile -t unlisted < <(comm -23 \
    <(expected_units | xargs -r -d '\n' realpath | sort -u) \
    <(units_of "$db_all" | xargs -r -d '\n' realpath | sort -u))
if [[ ${#unlisted[@]} -eq 0 ]]; then
    echo "    $(expected_units | wc -l) files, all among the $(units_of "$db_all" | wc -l)" \
        "translation units of the $preset build"
else
    printf '    in no build target: %s\n' "${unlisted[@]}"
    status=1
fi

# The code both platforms build includes the C library's headers that it needs for memory,
# integers and formatting, and the project's own ("..."); nothing of an operating system, and it
# calls nothing that reads a clock, does file I/O or allocates. On a target <unistd.h> or
# <sys/...> would compile against newlib's stubs and fail only at run time, so the compiler
# cannot be relied on to catch it.
allowed_headers='float|inttypes|iso646|limits|stdalign|stdarg|stdbool|stddef|stdint|stdio|stdnoreturn|string'
host_calls='\b(fopen|fclose|fread|fwrite|fprintf|printf|puts|fputs|getenv|malloc|calloc|realloc|free|clock_gettime|clock|time|exit|abort)[[:space:]]*[(]'
host_uses_of() { # host_uses_of <file or directory>...: each such include or call, file:line:text
    {
        grep -H -n -r -E '^[[:space:]]*#[[:space:]]*include[[:space:]]*<' --include='*.c' \
            --include='*.h' "$@" | grep -v -E "<($allowed_headers)[.]h>"
        grep -H -n -r -E "$host_calls" --include='*.c' --include='*.h' "$@"
    } || true
}
echo "==> the shared platform code uses no host header or call (${FCN_BOTH_PLATFORM_DIRS[*]})"
shared_dirs=()
for d in "${FCN_BOTH_PLATFORM_DIRS[@]}"; do shared_dirs+=("$FCN_ROOT/$d"); done
mapfile -t host_uses < <(host_uses_of "${shared_dirs[@]}")
if [[ ${#host_uses[@]} -eq 0 ]]; then
    echo "    $(find "${shared_dirs[@]}" -name '*.[ch]' | wc -l) files: the C library's" \
        "memory, integer and format functions and the project's own headers only"
else
    printf '    not for both platforms: %s\n' "${host_uses[@]}"
    status=1
fi

# ---------------------------------------------------------------- 2. cppcheck
echo "==> cppcheck (all project code, --platform=$cppcheck_platform)"
if run_cppcheck "$db_all" "$out/cppcheck-build-all" "$out/cppcheck.log"; then
    echo "    no findings"
else
    cat "$out/cppcheck.log"
    status=1
fi

# ---------------------------------------------------------------- 3. cppcheck MISRA
echo "==> cppcheck MISRA C:2012 addon ($(printf '%s/ ' "${misra_dirs[@]}"))"
if run_cppcheck_misra "$db_misra" "$out/cppcheck-build-misra" "$out/cppcheck-misra.log"; then
    echo "    no findings outside the documented deviations"
else
    cat "$out/cppcheck-misra.log"
    echo "    $(grep -c 'misra-c2012' "$out/cppcheck-misra.log" || true) MISRA finding(s)"
    status=1
fi

# ---------------------------------------------------------------- 4. clang-tidy
echo "==> clang-tidy"
if run_clang_tidy "$db_tidy" "$out/clang-tidy.log"; then
    echo "    $(units_of "$db_tidy" | wc -l) translation units clean"
else
    show "$out/clang-tidy.log" 'warning:|error:|ERROR' 80
    echo "    clang-tidy failed (full report: $out/clang-tidy.log)"
    status=1
fi

# ---------------------------------------------------------------- the target's C library
# Two readings of the code. The text of every project file the cm3 build compiles, as the
# compiler recorded it: the sources and each header they include (Ninja's dependency log), but
# third-party code; it shows the <inttypes.h> macros by name. And every translation unit of the
# cm3 build, the kernel's as well, through its own compile command with -E: it shows what any
# macro, the project's own ones too, adds to a format string. Findings of the second are
# reported for project files only, at the line where the macro was used.
run_format_check_nano() { # run_format_check_nano <log> <compile db> <file>...
    local log="$1" db="$2"
    shift 2
    python3 "$FCN_ROOT/scripts/format_check_nano.py" --compile-db "$db" --root "$FCN_ROOT" \
        "$@" >"$log" 2>&1
}
if [[ "$platform" == "cm3" ]]; then
    echo "==> newlib-nano formats (the cm3 build's project files, as written and preprocessed)"
    mapfile -t built < <(ninja -C "$FCN_BUILD_ROOT/$preset" -t deps | sed -n 's/^    //p' |
        grep -F "$FCN_ROOT/" | grep -v -F "$FCN_ROOT/third_party/" | sort -u)
    if [[ ${#built[@]} -eq 0 ]]; then
        echo "    Ninja's dependency log of $FCN_BUILD_ROOT/$preset names no project file"
        status=1
    elif run_format_check_nano "$out/format-nano.log" "$full_db" "${built[@]}"; then
        units="$(units_of "$FCN_BUILD_ROOT/$preset" | wc -l)"
        echo "    ${#built[@]} files and $units preprocessed translation units," \
            "no conversion that newlib-nano lacks"
    else
        cat "$out/format-nano.log"
        status=1
    fi
fi

# ---------------------------------------------------------------- 5. the analysers' own test
# "No findings" only means something if the same commands do find a defect that is known to
# be there. scripts/selftest/planted_violations.c holds one for each analyser. It gets the
# compile flags of a module of lib/ and goes through the functions used above, so a check
# that was switched off or suppressed for the project is missed here as well. Each analyser
# has to do both things the steps above rely on: name the planted defect in its report, and
# end with a failing exit status, which is what makes this script fail.
echo "==> analyser self-test (planted violations)"
planted="$FCN_ROOT/scripts/selftest/planted_violations.c"
python3 "$filter" "${cross[@]}" --retarget "$planted" "$full_db" "$out/db-selftest-tidy" \
    "$FCN_ROOT" lib
python3 "$filter" --plain-includes --retarget "$planted" "$full_db" "$out/db-selftest" \
    "$FCN_ROOT" lib

expect_failure() { # <tool name> <command...>: the command has to exit with a failure
    local tool="$1"
    shift
    if "$@"; then
        echo "    SELF-TEST FAILED: $tool exits 0 on the planted file, so findings would not fail this script"
        status=1
    fi
}
expect_failure "cppcheck" \
    run_cppcheck "$out/db-selftest" "$out/cppcheck-build-selftest" "$out/selftest-cppcheck.log"
expect_failure "the cppcheck MISRA addon" \
    run_cppcheck_misra "$out/db-selftest" "$out/cppcheck-build-selftest-misra" \
    "$out/selftest-cppcheck-misra.log"
expect_failure "clang-tidy" \
    run_clang_tidy "$out/db-selftest-tidy" "$out/selftest-clang-tidy.log"

expect_finding() { # <log file> <finding id> <tool name>
    if grep -q "$2" "$1"; then
        echo "    $3 reports $2"
    else
        echo "    SELF-TEST FAILED: $3 did not report the planted $2 (see $1)"
        status=1
    fi
}
expect_finding "$out/selftest-cppcheck.log" "arrayIndexOutOfBounds" "cppcheck"
expect_finding "$out/selftest-cppcheck.log" "duplicateExpression" "cppcheck"
expect_finding "$out/selftest-cppcheck-misra.log" "misra-c2012-15.6" "cppcheck MISRA addon"
expect_finding "$out/selftest-clang-tidy.log" "clang-analyzer-core.NullDereference" "clang-tidy"

if [[ "$platform" == "posix" ]]; then
    run_clang_format "$out/selftest-clang-format.log" "$planted" && format_caught=0 ||
        format_caught=1
    if [[ "$format_caught" -eq 1 ]]; then
        echo "    clang-format reports the unbraced if"
    else
        echo "    SELF-TEST FAILED: clang-format accepted the planted formatting defect"
        status=1
    fi
else
    # The format check has to fail on the planted file and report exactly its lines marked
    # "reported": each conversion nano lacks, and none of the ones it has. It reads the file as
    # written and preprocessed with the cm3 compile command of a module of lib/, as above; a
    # line that both readings report is counted once.
    planted_nano="$FCN_ROOT/scripts/selftest/planted_nano_formats.c"
    python3 "$filter" --retarget "$planted_nano" "$full_db" "$out/db-selftest-nano" \
        "$FCN_ROOT" lib
    expect_failure "the newlib-nano format check" \
        run_format_check_nano "$out/selftest-format-nano.log" \
        "$out/db-selftest-nano/compile_commands.json" "$planted_nano"
    wanted="$(grep -n '/\* reported \*/' "$planted_nano" | cut -d: -f1 | tr '\n' ' ')"
    got="$({ grep -o -E '^[^:]+:[0-9]+:' "$out/selftest-format-nano.log" || true; } |
        cut -d: -f2 | uniq | tr '\n' ' ')"
    if [[ -n "$wanted" && "$got" == "$wanted" ]]; then
        echo "    the newlib-nano format check reports the planted lines ${wanted% } (%llu first)"
    else
        echo "    SELF-TEST FAILED: the newlib-nano format check reported lines '${got% }'," \
            "the planted file marks '${wanted% }' (see $out/selftest-format-nano.log)"
        status=1
    fi
fi

# The check of the shared platform code has to name each host header and call planted for it,
# and only those (the lines marked "reported").
planted_host="$FCN_ROOT/scripts/selftest/planted_host_use.c"
wanted_host="$(grep -n '/\* reported \*/' "$planted_host" | cut -d: -f1 | sort -n | tr '\n' ' ')"
got_host="$(host_uses_of "$planted_host" | cut -d: -f2 | sort -n | uniq | tr '\n' ' ')"
if [[ -n "$wanted_host" && "$got_host" == "$wanted_host" ]]; then
    echo "    the shared-code check reports the planted lines ${wanted_host% }"
else
    echo "    SELF-TEST FAILED: the shared-code check reported lines '${got_host% }', the" \
        "planted file marks '${wanted_host% }'"
    status=1
fi

label="static analysis"
[[ "$platform" == "cm3" ]] && label="static analysis: cm3"
if [[ "$status" -eq 0 ]]; then
    echo "$label: clean"
else
    echo "$label: FINDINGS (reports in $out)"
fi
exit "$status"
