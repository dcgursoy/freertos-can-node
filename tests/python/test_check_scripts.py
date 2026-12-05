# SPDX-License-Identifier: MIT
"""The exit statuses of scripts/test-system.sh and scripts/check.sh around status 75, "only timing
tolerances missed, twice" (fcn_tools.timing.TIMING_MISSED):

  - test-system.sh exits with 75 only when its two functional runs passed and the timing run
    missed nothing but timing tolerances; a functional failure is 1, whatever the timing run
    did, so that a regression is never reported as a busy host;
  - check.sh does not stop at a 75 of test-system.sh or buglog-verify.sh: it runs the later
    steps, the bug log's verification among them, and exits with 75 at the end only if nothing
    failed outright;
  - CI (.github/workflows/ci.yml) does the same: a step that runs one of those scripts passes
    after a 75 and records it, when a check follows it in its job, and the job's last step then
    fails with 75 and names the steps that missed timing tolerances.

Each test of a script runs a copy of it (and of scripts/_common.sh) in a scratch directory,
with stand-ins for what it starts: for check.sh every step script, for test-system.sh cmake and
the virtual environment's Python, whose pytest runs end with the status the test gives them.
The tests of ci.yml run its steps' shell code the way the runner does, with stand-ins for the
scripts it starts.
"""
from __future__ import annotations

import itertools
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import fcn_tools
from fcn_tools.timing import TIMING_MISSED

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "scripts"
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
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


# -------------------------------------------------------------------------------- ci.yml


class Yaml:
    """A reader for the block YAML that ci.yml is written in, as far as these tests need it (the
    project's environment has no YAML package): mappings, sequences of mappings, plain and quoted
    one-line scalars, literal blocks ("|") and comments. Flow collections, anchors, folded blocks
    and multi-line plain scalars are not part of it."""

    def __init__(self, text: str) -> None:
        self.lines = text.splitlines()
        self.i = 0

    def peek(self) -> tuple[int, str] | None:
        """The indent and text of the next line that is not blank or a comment; None at the
        end."""
        while self.i < len(self.lines):
            text = self.lines[self.i].strip()
            if text and not text.startswith("#"):
                return len(self.lines[self.i]) - len(self.lines[self.i].lstrip(" ")), text
            self.i += 1
        return None

    def node(self, indent: int) -> dict | list:
        line = self.peek()
        if line is not None and line[1].startswith("- "):
            return self.sequence(line[0])
        return self.mapping(indent)

    def sequence(self, indent: int) -> list:
        items = []
        while (line := self.peek()) is not None and line[0] == indent and line[1].startswith("- "):
            # Without its "- ", the item's first line is the first entry of a mapping whose
            # entries are indented by two more.
            self.lines[self.i] = " " * (indent + 2) + line[1][2:]
            items.append(self.mapping(indent + 2))
        return items

    def mapping(self, indent: int) -> dict:
        entries: dict = {}
        while (line := self.peek()) is not None and line[0] == indent:
            key, colon, value = line[1].partition(":")
            assert colon, f"ci.yml:{self.i + 1}: not a mapping entry: {line[1]}"
            value = re.sub(r"\s#.*", "", value).strip()
            self.i += 1
            if value == "|":
                entries[key] = self.literal(indent)
            elif value:
                quoted = value[0] in "\"'" and value[-1] == value[0] and len(value) > 1
                entries[key] = value[1:-1] if quoted else value
            else:
                child = self.peek()
                nested = child is not None and (
                    child[0] > indent or (child[0] == indent and child[1].startswith("- ")))
                entries[key] = self.node(child[0]) if nested else ""
        return entries

    def literal(self, indent: int) -> str:
        """The literal block below a key indented by `indent`: its lines without their common
        indent, each ending with a newline (YAML's default "clip")."""
        lines = []
        while self.i < len(self.lines):
            line = self.lines[self.i]
            if line.strip() and len(line) - len(line.lstrip(" ")) <= indent:
                break
            lines.append(line)
            self.i += 1
        while lines and not lines[-1].strip():
            lines.pop()
        cut = min(len(line) - len(line.lstrip(" ")) for line in lines if line.strip())
        return "".join(line[cut:] + "\n" for line in lines)


# Each job of ci.yml and its steps, in order.
JOBS: dict[str, list[dict]] = {
    name: job["steps"] for name, job in Yaml(WORKFLOW.read_text()).node(0)["jobs"].items()}

# A script's call in a step's shell code: its name under scripts/ and its options.
SCRIPT_CALL = re.compile(r"scripts/([\w.-]+\.sh)((?: --?[\w-]+)*)")

# The scripts that check.sh carries on after a 75 of, as called there ("buglog-verify.sh
# --target").
TIMING_TOLERANT = ["".join(call) for call in re.findall(
    r'^timing_tolerant "\$here/([\w.-]+\.sh)"(.*)$', (SCRIPTS / "check.sh").read_text(), re.M)]


def checks(step: dict) -> bool:
    """Whether the step runs only when every step before it passed (no status function in its
    condition, or success()), as a check does; upload steps run always()."""
    return not re.search(r"\b(always|failure|cancelled)\(\)", step.get("if", ""))


def ci_step(call: str) -> tuple[str, int]:
    """The job of ci.yml, and the index of its step, that runs scripts/<call>."""
    found = [(job, index) for job, steps in JOBS.items() for index, step in enumerate(steps)
             if call in {"".join(c) for c in SCRIPT_CALL.findall(step.get("run", ""))}]
    assert len(found) == 1, f"steps of ci.yml that run scripts/{call}: {found}"
    return found[0]


def followed_by_a_check(call: str) -> bool:
    """Whether a check of ci.yml runs after the step that runs scripts/<call>."""
    job, index = ci_step(call)
    return any(checks(later) for later in JOBS[job][index + 1:])


# The scripts of TIMING_TOLERANT whose step in ci.yml has a check after it, which must not be
# left unrun after a 75. (A script that is its job's last check fails the job there.)
CARRYING_ON = [call for call in TIMING_TOLERANT if followed_by_a_check(call)]


def run_step(step: dict, cwd: Path, env: dict[str, str]) -> tuple[subprocess.CompletedProcess,
                                                                 dict[str, str]]:
    """Runs a step's shell code as the runner does (GitHub's default shell is `bash -e {0}`),
    in cwd with the environment env; returns the result and the outputs the step wrote to
    $GITHUB_OUTPUT."""
    shell = {None: ["bash", "-e"],
             "bash": ["bash", "--noprofile", "--norc", "-eo", "pipefail"]}[step.get("shell")]
    (cwd / "step.sh").write_text(step["run"])
    output = cwd / "github-output"
    output.write_text("")
    # env may hold a GITHUB_OUTPUT already (on CI, the runner's, as these tests run in a step of
    # their own): this file must replace it, so that a step never writes to the runner's file.
    out = subprocess.run([*shell, str(cwd / "step.sh")], cwd=cwd,
                         env={**env, "GITHUB_OUTPUT": str(output)},
                         capture_output=True, text=True, timeout=60)
    return out, dict(line.split("=", 1) for line in output.read_text().splitlines())


# A step output in an expression: steps.<id>.outputs.<name>.
STEP_OUTPUT = r"steps\.([\w-]+)\.outputs\.([\w-]+)"


def runs(step: dict, outputs: dict[str, dict[str, str]]) -> bool:
    """Whether the runner runs the step when every step before it passed and the steps' outputs
    are `outputs`: its condition, of step outputs, ||, && and success() (the default), is
    evaluated with an output that was not set being '', as on the runner."""
    condition = step.get("if", "success()").strip()
    if condition.startswith("${{"):
        condition = condition[3:].removesuffix("}}")
    python = re.sub(STEP_OUTPUT, lambda m: repr(outputs.get(m[1], {}).get(m[2], "")), condition)
    python = python.replace("||", " or ").replace("&&", " and ")
    return bool(eval(python, {"__builtins__": {}, "success": lambda: True}))


def expand(value: str, outputs: dict[str, dict[str, str]]) -> str:
    """The value with each ${{ steps.<id>.outputs.<name> }} replaced as the runner does."""
    return re.sub(r"\$\{\{\s*" + STEP_OUTPUT + r"\s*\}\}",
                  lambda m: outputs.get(m[1], {}).get(m[2], ""), value)


def keyword(call: str) -> str:
    """The keyword that gives a stand-in's status in run_ci_step, as in Copy.run
    ("buglog-verify.sh --target": buglog_verify__target)."""
    return call.replace(".sh", "").replace(" --", "__").replace("-", "_")


@pytest.fixture
def stand_ins(tmp_path, monkeypatch) -> Copy:
    """A scratch checkout whose scripts/ holds a stand-in for each script of TIMING_TOLERANT,
    in an environment that has a GITHUB_OUTPUT, as on the runner, whose file must stay empty."""
    runner_output = tmp_path / "runner-output"
    runner_output.write_text("")
    monkeypatch.setenv("GITHUB_OUTPUT", str(runner_output))
    copy = Copy(tmp_path, "check.sh")
    for call in TIMING_TOLERANT:
        executable(copy.scripts / call.split()[0], STEP_STAND_IN)
    return copy


def run_ci_step(copy: Copy, step: dict, env: dict[str, str] | None = None,
                **statuses: int) -> tuple[subprocess.CompletedProcess, dict[str, str], list[str]]:
    """run_step in the stand-ins' checkout, each keyword giving a stand-in's status as for
    Copy.run; returns also the stand-ins' calls."""
    copy.calls.write_text("")
    copy.statuses.write_text("".join(
        f"{name.replace('__', ' --').replace('_', '-')}={status}\n"
        for name, status in statuses.items()))
    out, outputs = run_step(step, copy.root, {**copy.env, **(env or {})})
    assert Path(os.environ["GITHUB_OUTPUT"]).read_text() == "", "step wrote to the runner's file"
    return out, outputs, copy.calls.read_text().splitlines()


def test_the_reader_of_ci_yml_finds_every_step_and_its_keys():
    keys = {"name", "id", "if", "uses", "with", "run", "env", "shell", "continue-on-error",
            "timeout-minutes", "working-directory"}
    assert JOBS and all(JOBS.values()), JOBS
    for job, steps in JOBS.items():
        for step in steps:
            assert set(step) <= keys and ("run" in step) != ("uses" in step), (job, step)
            assert all(isinstance(step.get(key, ""), str) for key in ("if", "run")), step
    # Every script check.sh carries on after a 75 of runs in exactly one step of ci.yml.
    assert TIMING_TOLERANT and all(ci_step(call) for call in TIMING_TOLERANT), TIMING_TOLERANT


@pytest.mark.parametrize("call", CARRYING_ON)
def test_ci_carries_on_after_a_timing_miss_of(stand_ins, call):
    job, index = ci_step(call)
    step = JOBS[job][index]
    assert step.get("id"), f"the step that runs scripts/{call} needs an id for its output"
    assert step.get("continue-on-error", "false") == "false", step
    name, called = keyword(call), call.replace(".sh", "")
    out, outputs, calls = run_ci_step(stand_ins, step)
    assert (out.returncode, outputs, calls) == (0, {}, [called]), out.stdout + out.stderr
    # After a 75 the step passes, so that the checks after it run, and records the miss.
    out, outputs, calls = run_ci_step(stand_ins, step, **{name: TIMING_MISSED})
    assert out.returncode == 0, out.stdout + out.stderr
    assert (outputs, calls) == ({"timing-missed": f"scripts/{call}"}, [called])
    # Any other failure fails the step, and so the job, at once.
    for status in (1, 2):
        out, outputs, _ = run_ci_step(stand_ins, step, **{name: status})
        assert (out.returncode, outputs) == (status, {}), out.stdout + out.stderr


@pytest.mark.parametrize("job", sorted({ci_step(call)[0] for call in CARRYING_ON}))
def test_ci_fails_at_the_end_of_the_job_after_a_timing_miss(stand_ins, job):
    # The steps of the job that record a 75, and what each records.
    recorded = {}
    for call in CARRYING_ON:
        where, index = ci_step(call)
        if where == job:
            step = JOBS[job][index]
            _, outputs, _ = run_ci_step(stand_ins, step, **{keyword(call): TIMING_MISSED})
            recorded[step.get("id")] = outputs
    last = [step for step in JOBS[job] if checks(step)][-1]
    assert not runs(last, {}), f"the last check of {job} runs without a timing miss: {last}"
    # Its failure must fail the job.
    assert last.get("continue-on-error", "false") == "false", last
    for missed in itertools.chain.from_iterable(
            itertools.combinations(recorded, n) for n in range(1, len(recorded) + 1)):
        outputs = {id_: recorded[id_] for id_ in missed}
        assert runs(last, outputs), (missed, last)
        env = {key: expand(value, outputs) for key, value in last.get("env", {}).items()}
        out, _, _ = run_ci_step(stand_ins, last, env)
        assert out.returncode == TIMING_MISSED, out.stdout + out.stderr
        listed = [line.strip() for line in out.stdout.splitlines() if line.startswith("  ")]
        assert listed == [recorded[id_]["timing-missed"] for id_ in missed], out.stdout
