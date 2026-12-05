#!/usr/bin/env bash
# The checks that have to pass before a commit, in the order CI runs them.
#   scripts/check.sh
#
# CI (.github/workflows/ci.yml) runs these same scripts and, around them, the steps that only
# make sense on the runner: it creates and verifies the SocketCAN interface vcan0 and runs the
# timing benchmark for the record. CI runs the target's steps (cm3) in a job of their own, in
# parallel with the rest. CI also checks the executable bits in the git index; the first step
# here checks them too, and new scripts as well, so a missing bit fails before the commit.
#
# The target's steps need the cross toolchain, newlib for it and QEMU (its static analysis,
# cppcheck and clang-tidy instead of QEMU). On a machine without them they say so and pass,
# unless FCN_REQUIRE_TARGET=1.
#
# The first step that fails ends the check, with that step's exit status, with one exception:
# scripts/test-system.sh and scripts/buglog-verify.sh (both runs) exit with 75 when all that
# went wrong was a timing tolerance missed twice, and after a 75 the check carries on. Such a
# miss says that the host did not keep time or that the timing regressed, and only a repetition
# on an idle machine tells which; stopping there would leave the later steps unrun, the bug
# log's verification among them, and so hide a regression they would have caught. CI does the
# same: in its check job such a step passes and records the miss, the later steps run, and the
# job's last step fails the job with 75 and names those steps; in the target job the bug log's
# run is the last check, so a 75 there leaves nothing unrun. tests/python/test_check_scripts.py
# holds ci.yml to this.
#
# Exit status: 0 when every step passed; 75 when every step passed except for timing misses of
# those two scripts (listed at the end); otherwise the status of the step that failed outright,
# also when a timing miss came before it.
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
here="$FCN_ROOT/scripts"

step() {
    echo
    echo "################################################################ $*"
}

# timing_tolerant <script> [<argument>...] runs a step whose exit status 75 means "only timing
# tolerances missed": it notes the step and returns, so that the later steps still run. Any
# other failure ends the check with the step's status.
timing_missed=()
timing_tolerant() {
    local what="${1#"$FCN_ROOT/"}${2:+ ${*:2}}"
    local rc=0
    "$@" || rc=$?
    if [[ "$rc" -eq 75 ]]; then
        echo "check: $what missed only timing tolerances (status 75); the later steps run anyway"
        timing_missed+=("$what")
    elif [[ "$rc" -ne 0 ]]; then
        exit "$rc"
    fi
}

step "scripts are executable in the git index"
# The work tree is edited on Windows with core.fileMode=false, so a plain `git add` records a
# new script as 100644 and CI then fails with 'Permission denied'. A tracked script must be
# 100755 in the index (CI's own check), and a script git does not track yet must be added with
# `git add --chmod=+x` first; once the index says 100755, later plain `git add`s keep it.
# _common.sh is sourced by the others, never run, and stays non-executable.
if git -C "$FCN_ROOT" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    bad="$(git -C "$FCN_ROOT" ls-files -s 'scripts/*.sh' | grep -v '/_common\.sh$' |
        grep -v '^100755' || true)"
    untracked="$(git -C "$FCN_ROOT" ls-files --others --exclude-standard 'scripts/*.sh')"
    if [ -n "$bad" ]; then echo "not executable in the index:"; echo "$bad"; fi
    if [ -n "$untracked" ]; then
        echo "not in the index yet (add with: git add --chmod=+x <file>):"; echo "$untracked"
    fi
    if [ -n "$bad$untracked" ]; then exit 1; fi
    echo "every script in scripts/ is 100755 in the index"
else
    echo "not a git work tree: nothing to check"
fi

step "generated code: app/gen and the test table are what dbc/fcn.dbc gives"
"$here/codegen-check.sh"

step "static analysis"
"$here/static-analysis.sh"

step "static analysis: cm3"
"$here/static-analysis.sh" --target cm3

step "build: debug and release, warnings as errors"
"$here/build.sh" debug release

step "build: cm3, warnings as errors"
"$here/test-target.sh" --build-only

step "unit tests and platform self-tests under ASan + UBSan"
"$here/test-unit.sh" asan

step "unit tests that start threads, under ThreadSanitizer"
"$here/test-tsan.sh"

step "coverage of lib/ and platform/common/"
"$here/coverage.sh"

step "target: unit tests, link contract, boot and node scenarios in QEMU"
"$here/test-target.sh"

step "system tests"
timing_tolerant "$here/test-system.sh"

step "bug log: every entry can be re-created and is still caught"
timing_tolerant "$here/buglog-verify.sh"

step "bug log: the target's entries, re-created and caught in QEMU"
timing_tolerant "$here/buglog-verify.sh" --target

echo
if [[ ${#timing_missed[@]} -gt 0 ]]; then
    echo "check: every other step passed, but these missed timing tolerances (status 75):"
    printf '  %s\n' "${timing_missed[@]}"
    echo "the host did not keep time or the timing regressed: repeat on an otherwise idle machine"
    exit 75
fi
echo "check: all steps passed"
