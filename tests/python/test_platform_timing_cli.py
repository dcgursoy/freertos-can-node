"""bench/platform_timing.py's command line since phase 6: --out, the load check of every bench
(--max-load, --allow-loaded, exit status 3), and the refusal of a self-test or a script that is
not the tree's before anything is measured (exit status 4), as every bench refuses them. Nothing
is measured here: the measurement is the self-test's, and its figures are the host's. The
refusals run the bench with a stand-in self-test (FCN_SELFTEST) that notes every measurement it
is asked for."""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from fcn_tools import paths, results

BENCH = paths.REPO_ROOT / "bench" / "platform_timing.py"


def run(*args: str, script: Path = BENCH,
        env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                          timeout=60, cwd=paths.REPO_ROOT, check=False, env=env)


def test_the_help_names_the_output_directory_and_the_load_check():
    done = run("--help")
    assert done.returncode == 0
    for option in ("--seconds", "--replot", "--out", "--max-load", "--allow-loaded"):
        assert option in done.stdout
    assert f"default {results.DEFAULT_LOAD_LIMIT}" in done.stdout


def test_a_replot_reads_the_output_directory_it_is_given(tmp_path):
    # Nothing in tmp_path to redraw: it says so and writes nothing, whatever results/ holds.
    done = run("--replot", "--out", str(tmp_path))
    assert done.returncode == 1 and "nothing to replot" in done.stderr
    assert list(tmp_path.iterdir()) == []


def test_a_load_limit_must_be_a_positive_number():
    # A usage error, before anything is built or measured.
    done = run("--max-load", "0", "--out", "/nonexistent-never-written")
    assert done.returncode == 2 and "positive" in done.stderr


# ------------------------------------------------------- the self-test and the script, first


def _stand_in(tmp_path: Path, version_line: str | None) -> tuple[Path, Path]:
    """A stand-in for plat_selftest: `--version` prints `version_line` (None: a usage error, as
    a self-test without --version gives); every other command, a measurement, is noted in the
    returned log and fails, so that a bench that gets that far stops there."""
    log = tmp_path / "measured.txt"
    program = tmp_path / "plat_selftest"
    version = ("printf '%s\\n' 'usage: plat_selftest tick ...' >&2; exit 2" if version_line is None
               else f"printf '%s\\n' '{version_line}'; exit 0")
    program.write_text("#!/bin/sh\n"
                       f"if [ \"$*\" = --version ]; then {version}; fi\n"
                       f"echo \"$*\" >> '{log}'\n"
                       "exit 1\n")
    program.chmod(0o755)
    return program, log


def _bench(program: Path, out: Path, script: Path = BENCH) -> subprocess.CompletedProcess:
    """The bench run as a test of it, on `program`, with this checkout's fcn_tools whatever the
    virtual environment's editable install points at, on a host loaded or not (the check of
    the load comes first and is tested above)."""
    env = dict(os.environ, FCN_SELFTEST=str(program),
               PYTHONPATH=str(paths.REPO_ROOT / "tools"))
    return run("--seconds", "1", "--allow-loaded", "--out", str(out), script=script, env=env)


def _tree_id() -> str:
    return results.tree_build_id(results.provenance())


def test_a_self_test_of_this_tree_is_measured(tmp_path):
    # The control of the refusals below: the bench runs the stand-in it is given, so a check
    # that came after the measurement would have let them measure as well.
    program, log = _stand_in(tmp_path, f"plat_selftest build {_tree_id()}")
    done = _bench(program, tmp_path / "out")
    assert done.returncode == 1, done.stdout + done.stderr
    assert log.read_text().splitlines() == ["tick stock 1"]
    assert not (tmp_path / "out" / "platform_timing.json").exists()


@pytest.mark.parametrize("version_line, refusal", [
    ("plat_selftest build " + "f" * 40, "plat_selftest ({path}) is build " + "f" * 40),
    # A self-test from before it had --version: it cannot say, so it is not measured.
    (None, "{path} --version does not report a build id (status 2"),
], ids=["another tree", "no build id"])
def test_a_self_test_that_is_not_the_tree_s_is_refused_before_anything_is_measured(
        tmp_path, version_line, refusal):
    program, log = _stand_in(tmp_path, version_line)
    done = _bench(program, tmp_path / "out")
    assert done.returncode == results.EXIT_BUILD_MISMATCH, done.stdout + done.stderr
    assert done.stderr.startswith(f"no result written: the tree is build {_tree_id()}, but ")
    assert refusal.format(path=program) in done.stderr
    assert "scripts/build.sh release" in done.stderr
    assert not log.exists() and done.stdout == ""
    assert not (tmp_path / "out").exists()


def test_a_script_of_another_checkout_is_refused_before_anything_is_measured(tmp_path):
    # The stand-in is the tree's build: the script alone is refused.
    other = tmp_path / "other"
    (other / "bench").mkdir(parents=True)
    (other / "CMakePresets.json").write_text("{}\n")
    copy = other / "bench" / "platform_timing.py"
    copy.write_bytes(BENCH.read_bytes() + b"# another checkout's change\n")
    program, log = _stand_in(tmp_path, f"plat_selftest build {_tree_id()}")
    done = _bench(program, tmp_path / "out", script=copy)
    assert done.returncode == results.EXIT_BUILD_MISMATCH, done.stdout + done.stderr
    assert re.match(rf"no result written: the bench script {re.escape(str(copy))} is not "
                    rf"{re.escape(str(BENCH))}", done.stderr), done.stderr
    assert not log.exists() and done.stdout == ""
    assert not (tmp_path / "out").exists()


def test_the_self_test_reports_the_build_id_its_build_s_node_reports():
    # The real self-test of the release build: what the check above asks it, it answers, with
    # the id of the build it is part of.
    selftest = paths.selftest_binary()
    node = paths.node_binary()
    for binary in (selftest, node):
        if not binary.exists():
            pytest.fail(f"{binary} not found: build it with scripts/build.sh release",
                        pytrace=False)
    done = subprocess.run([str(selftest), "--version"], capture_output=True, text=True,
                          timeout=30, check=False)
    assert done.returncode == 0 and done.stderr == "", done.stderr
    assert done.stdout == f"plat_selftest build {results.binary_build_id(node)}\n"
    assert results.binary_build_id(selftest) == results.binary_build_id(node)
