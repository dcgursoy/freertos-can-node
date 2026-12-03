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
source "$(dirname "${BASH_SOURCE[0]}")/_common.sh"
here="$FCN_ROOT/scripts"

step() {
    echo
    echo "################################################################ $*"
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
"$here/test-system.sh"

step "bug log: every entry can be re-created and is still caught"
"$here/buglog-verify.sh"

step "bug log: the target's entries, re-created and caught in QEMU"
"$here/buglog-verify.sh" --target

echo
echo "check: all steps passed"
