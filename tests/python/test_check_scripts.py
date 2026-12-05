# SPDX-License-Identifier: MIT
"""The exit statuses of scripts/test-system.sh and scripts/check.sh around status 75, "only timing
tolerances missed, twice" (fcn_tools.timing.TIMING_MISSED):

  - test-system.sh exits with 75 only when its two functional runs passed and the timing run
    missed nothing but timing tolerances; a functional failure is 1, whatever the timing run
    did, so that a regression is never reported as a busy host;
  - check.sh does not stop at a 75 of test-system.sh or buglog-verify.sh: it runs the later
    steps, the bug log's verification among them, and exits with 75 at the end only if nothing
    failed outright.

Each test runs a copy of the real script (and of scripts/_common.sh) in a scratch directory,
with stand-ins for what it starts: for check.sh every step script, for test-system.sh cmake and
the virtual environment's Python, whose pytest runs end with the status the test gives them.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import fcn_tools
from fcn_tools.timing import TIMING_MISSED

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
TOOLS = Path(fcn_tools.__file__).resolve().parents[1]

# A step script of check.sh: logs its call ("<name> <arguments>") and ends with the status
# that STUB_STATUSES gives that call ("<call>=<status>" lines), 0 if none.
STEP_STAND_IN = """#!/bin/sh
call="$(basename "$0" .sh)${1:+ $*}"
echo "$call" >>"$STUB_CALLS"
status="$(awk -F= -v call="$call" '$1 == call { print $2 }' "$STUB_STATUSES")"
exit "${status:-0}"
"""

# The virtual environment's Python under test-system.sh. A pytest run, or the timing run
# (python -m fcn_tools.timing, which would run pytest), logs its tag and ends with the status
# STUB_STATUSES gives that tag; anything else (the check that fcn_tools is this checkout's) is
# left to the real interpreter.
PYTHON_STAND_IN = f"""#!/bin/sh
case "$1 $2" in
"-m pytest")
    for arg; do
        case "$arg" in --junitxml=*) tag="${{arg##*/pytest-}}"; tag="${{tag%.xml}}" ;; esac
    done ;;
"-m fcn_tools.timing") tag=timing ;;
*) exec "{sys.executable}" "$@" ;;
esac
echo "$tag" >>"$STUB_CALLS"
status="$(awk -F= -v tag="$tag" '$1 == tag {{ print $2 }}' "$STUB_STATUSES")"
exit "${{status:-0}}"
"""


def executable(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(0o755)
    return path


class Copy:
    """A scratch checkout holding a copy of one script of scripts/ and of _common.sh."""

    def __init__(self, root: Path, script: str) -> None:
        self.root = root / "checkout"
        self.scripts = self.root / "scripts"
        self.scripts.mkdir(parents=True)
        for name in (script, "_common.sh"):
            shutil.copy2(SCRIPTS / name, self.scripts / name)
        self.script = self.scripts / script
        self.calls = root / "calls.txt"
        self.statuses = root / "statuses.txt"
        self.env = dict(os.environ, STUB_CALLS=str(self.calls), STUB_STATUSES=str(self.statuses),
                        FCN_BUILD_ROOT=str(root / "build"),
                        # Not inside a git work tree, whatever holds the scratch directory.
                        GIT_CEILING_DIRECTORIES=str(root))

    def run(self, **statuses: int) -> tuple[subprocess.CompletedProcess, list[str]]:
        """Run the script; each keyword gives the status of one call or tag, its name spelt
        with "_" for "-" and "__" for " --" (buglog_verify__target: "buglog-verify --target")."""
        self.calls.write_text("")
        self.statuses.write_text("".join(
            f"{name.replace('__', ' --').replace('_', '-')}={status}\n"
            for name, status in statuses.items()))
        out = subprocess.run(["bash", str(self.script)], cwd=self.root, env=self.env,
                             capture_output=True, text=True, timeout=60)
        return out, self.calls.read_text().splitlines()


# ------------------------------------------------------------------------- test-system.sh


@pytest.fixture
def test_system(tmp_path) -> Copy:
    copy = Copy(tmp_path, "test-system.sh")
    # The fcn_tools under test, at the place test-system.sh requires it to be imported from.
    (copy.root / "tools").symlink_to(TOOLS, target_is_directory=True)
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    executable(venv / "bin" / "python", PYTHON_STAND_IN)
    stubs = tmp_path / "bin"
    stubs.mkdir()
    executable(stubs / "cmake", "#!/bin/sh\nexit 0\n")
    copy.env.update(FCN_VENV=str(venv), PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}")
    return copy


@pytest.mark.parametrize("functional, functional_asan, timing, expected", [
    (0, 0, 0, 0),
    (5, 5, 0, 0),                              # "no tests selected" is no failure
    (0, 0, TIMING_MISSED, TIMING_MISSED),
    (0, 0, 1, 1),
    (1, 0, 0, 1),
    (0, 1, 0, 1),
    # A functional failure stays one, whatever the timing run did.
    (1, 0, TIMING_MISSED, 1),
    (0, 1, TIMING_MISSED, 1),
    (2, 0, TIMING_MISSED, 1),                  # an interrupted functional run
])
def test_test_system_exits_with_75_only_when_nothing_but_timing_failed(
        test_system, functional, functional_asan, timing, expected):
    out, calls = test_system.run(functional=functional, functional_asan=functional_asan,
                                 timing=timing)
    assert out.returncode == expected, out.stdout + out.stderr
    # A failed run does not stop the others.
    assert calls == ["functional", "functional-asan", "timing"], out.stdout + out.stderr


# ------------------------------------------------------------------------------ check.sh


@pytest.fixture
def check(tmp_path) -> Copy:
    copy = Copy(tmp_path, "check.sh")
    for name in set(re.findall(r'"\$here/([\w.-]+\.sh)"', copy.script.read_text())):
        executable(copy.scripts / name, STEP_STAND_IN)
    return copy


def test_check_runs_every_step_when_they_pass(check):
    out, calls = check.run()
    assert out.returncode == 0, out.stdout + out.stderr
    assert out.stdout.rstrip().endswith("check: all steps passed"), out.stdout
    assert calls[-3:] == ["test-system", "buglog-verify", "buglog-verify --target"], calls


@pytest.mark.parametrize("missed, listed", [
    ({"test_system": TIMING_MISSED}, ["scripts/test-system.sh"]),
    ({"buglog_verify": TIMING_MISSED}, ["scripts/buglog-verify.sh"]),
    ({"buglog_verify__target": TIMING_MISSED}, ["scripts/buglog-verify.sh --target"]),
    ({"test_system": TIMING_MISSED, "buglog_verify": TIMING_MISSED},
     ["scripts/test-system.sh", "scripts/buglog-verify.sh"]),
])
def test_check_carries_on_after_a_timing_miss_and_ends_with_75(check, missed, listed):
    _, every_step = check.run()
    out, calls = check.run(**missed)
    assert out.returncode == TIMING_MISSED, out.stdout + out.stderr
    assert calls == every_step               # the bug log's verification ran too
    lines = out.stdout.splitlines()
    summary = lines.index("check: every other step passed, but these missed timing tolerances "
                          "(status 75):")
    end = summary + 1 + len(listed)
    assert lines[summary + 1:end] == [f"  {s}" for s in listed], out.stdout
    assert lines[end].startswith("the host did not keep time"), out.stdout   # nothing else
    assert "check: all steps passed" not in out.stdout


def test_check_fails_with_a_later_outright_failure_after_a_timing_miss(check):
    out, calls = check.run(test_system=TIMING_MISSED, buglog_verify=1)
    assert out.returncode == 1, out.stdout + out.stderr
    assert calls[-2:] == ["test-system", "buglog-verify"], calls     # it stops there


@pytest.mark.parametrize("status", [1, 2])
def test_check_stops_at_an_outright_failure(check, status):
    out, calls = check.run(test_system=status)
    assert out.returncode == status, out.stdout + out.stderr
    assert calls[-1] == "test-system", calls
