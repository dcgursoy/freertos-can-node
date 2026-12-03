"""The build id of a Cortex-M3 program (tools/fcn_tools/results.py, binary_build_id()'s ELF
branch): an Arm ELF cannot be run with --version on the host, so its id is read from the bytes of
its fcn_build_id symbol. On files made here byte by byte (test_elf.make_elf), on the real ELF
files of the cm3 build when there is one (against the id that build generated), and through
require_tree_build() and write_result(), which must refuse an ELF of another tree before anything
is measured or written, naming the preset that builds it again."""
from __future__ import annotations

import json
import re
import sys

import pytest

from fcn_tools import elf, paths, results
from test_elf import make_elf

COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIRTY = f"{COMMIT}-dirty-0123456789ab"
CLEAN = {"git_commit": COMMIT, "git_modified_files": []}
RODATA = 0x21002400


@pytest.fixture(autouse=True)
def _a_bench_of_this_checkout(monkeypatch):
    """As in test_results.py: the script running stands for a bench of this checkout."""
    monkeypatch.setattr(sys, "argv", [str(paths.REPO_ROOT / "bench" / "platform_timing.py")])


def arm_elf(tmp_path, build_id: str | None, name: str = "fcn_node_cm3_a.elf",
            machine: int = elf.EM_ARM, pad: int = 3):
    """An ELF32 Arm file whose .rodata holds `build_id` and a NUL (and `pad` bytes after it, as
    an array of char in a section shared with other data has), with the symbol fcn_build_id
    over the id and its NUL; without the symbol if `build_id` is None."""
    text = (build_id or "x").encode() + b"\0"
    symbols = [] if build_id is None else [
        ("fcn_build_id", RODATA, len(text), elf.STT_OBJECT, elf.STB_GLOBAL, ".rodata")]
    data = make_elf(
        sections=[(".text", elf.SHT_PROGBITS, elf.SHF_ALLOC | elf.SHF_EXECINSTR, 0x21002100,
                   b"\0" * 32),
                  (".rodata", elf.SHT_PROGBITS, elf.SHF_ALLOC, RODATA, text + b"\xa5" * pad)],
        symbols=[("other", RODATA, 1, elf.STT_OBJECT, elf.STB_LOCAL, ".rodata"), *symbols],
        machine=machine)
    path = tmp_path / name
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("build_id", [COMMIT, DIRTY, "unknown"])
def test_the_build_id_of_an_arm_elf_is_its_fcn_build_id_symbol(tmp_path, build_id):
    assert results.binary_build_id(arm_elf(tmp_path, build_id)) == build_id


def test_an_arm_elf_without_the_symbol_is_refused(tmp_path):
    with pytest.raises(results.BuildIdMismatch, match="without a readable fcn_build_id"):
        results.binary_build_id(arm_elf(tmp_path, None))


def test_an_arm_elf_whose_symbol_holds_no_build_id_is_refused(tmp_path):
    with pytest.raises(results.BuildIdMismatch, match="which is no build id"):
        results.binary_build_id(arm_elf(tmp_path, "not-an-id"))


@pytest.mark.parametrize("keep", [30, 200])
def test_a_truncated_arm_elf_is_refused(tmp_path, keep):
    """Cut inside the header's table offsets (30 bytes: the machine is still readable) and
    inside the sections (200): elf.parse() refuses both, and so does the build id."""
    path = arm_elf(tmp_path, COMMIT)
    path.write_bytes(path.read_bytes()[:keep])
    with pytest.raises(results.BuildIdMismatch, match="without a readable fcn_build_id"):
        results.binary_build_id(path)


def test_an_elf_for_another_machine_is_asked_for_its_version(tmp_path):
    """Only e_machine 40 is read: any other ELF is a program to run, which this one is not (no
    execute permission), so the --version path refuses it."""
    path = arm_elf(tmp_path, COMMIT, machine=62)
    with pytest.raises(results.BuildIdMismatch, match="cannot be run|does not report"):
        results.binary_build_id(path)


def test_require_tree_build_refuses_a_stale_arm_elf_and_takes_the_tree_s(tmp_path):
    good = arm_elf(tmp_path, COMMIT, "good.elf")
    stale = arm_elf(tmp_path, "f" * 40, "stale.elf")
    assert results.require_tree_build({"fcn_node_cm3_a": good}, None, CLEAN) == COMMIT
    with pytest.raises(results.BuildIdMismatch) as raised:
        results.require_tree_build({"fcn_node_cm3_a": good, "fcn_node_cm3_b": stale}, None, CLEAN)
    message = str(raised.value)
    assert f"fcn_node_cm3_b ({stale}) is build {'f' * 40}" in message
    assert "fcn_node_cm3_a" not in message
    # An Arm ELF is built by the cm3 preset: the refusal says so, not the host's release.
    assert "build them from this tree (scripts/build.sh cm3)," in message


def test_the_refusal_names_the_preset_of_each_stale_binary(tmp_path):
    """The command a refusal gives builds what is stale: the cm3 preset for an Arm ELF, the
    release preset for a host program, both for both."""
    stale_elf = arm_elf(tmp_path, "f" * 40, "stale.elf")
    host = tmp_path / "fcn_flash"
    host.write_text(f"#!/bin/sh\necho 'fcn_flash 0.1.0 build {'e' * 40}'\n")
    host.chmod(0o755)
    hints = {}
    for name, binaries in (("cm3", {"fcn_node_cm3_a": stale_elf}),
                           ("release", {"fcn_flash": host}),
                           ("both", {"fcn_flash": host, "fcn_node_cm3_a": stale_elf})):
        hints[name] = results.binaries_mismatch(binaries, CLEAN)
    assert "(scripts/build.sh cm3)," in hints["cm3"]
    assert "(scripts/build.sh release)," in hints["release"]
    assert "(scripts/build.sh cm3 release)," in hints["both"]
    # An id a run reported, with no stale binary: the presets of the binaries that ran, or the
    # release build's when the bench named none (a phase-6 bench that only reports ids).
    assert "(scripts/build.sh release)," in results.binaries_mismatch({}, CLEAN,
                                                                     {"node": "f" * 40})
    current = arm_elf(tmp_path, COMMIT, "current.elf")
    assert "(scripts/build.sh cm3)," in results.binaries_mismatch(
        {"fcn_node_cm3_a": current}, CLEAN, {"node A": "f" * 40})


def test_write_result_refuses_a_stale_arm_elf_and_writes_nothing(tmp_path, monkeypatch):
    real = results.provenance()  # once: see the test below
    monkeypatch.setattr(results, "provenance", lambda: {**real, **CLEAN})
    stale = arm_elf(tmp_path, "f" * 40)
    out = tmp_path / "out"
    with pytest.raises(results.BuildIdMismatch, match="is build f{40}"):
        results.write_result("probe", {}, out_dir=out, binaries={"fcn_node_cm3_a": stale})
    assert not (out / "probe.json").exists()


def test_write_result_records_an_arm_elf_of_the_tree(tmp_path, monkeypatch):
    """With a clean tree's provenance (git's status and diff of a dirty tree take minutes on the
    9p mount of a Windows drive): the ELF of that commit is recorded with its id."""
    real = results.provenance()
    monkeypatch.setattr(results, "provenance", lambda: {**real, **CLEAN})
    tree = COMMIT
    node = arm_elf(tmp_path, tree)
    path = results.write_result("probe", {}, out_dir=tmp_path / "out",
                                binaries={"fcn_node_cm3_a": node},
                                binary_sha256={"fcn_node_cm3_a": results.sha256_of(node)})
    build = json.loads(path.read_text())["build"]
    assert build["binaries"]["fcn_node_cm3_a"]["build_id"] == tree


CM3_ELFS = {"fcn_boot_cm3": paths.cm3_boot_binary(), "fcn_node_cm3_a": paths.cm3_node("a", ".elf"),
            "fcn_node_cm3_b": paths.cm3_node("b", ".elf")}


#: The source the cm3 build generated for fcn_build_id (cmake/FcnBuildId.cmake): the id the
#: build put into every program it linked, written by CMake, not read from an ELF.
CM3_BUILD_ID_SOURCE = paths.build_root() / "cm3" / "fcn_build_id.c"
_GENERATED_ID = re.compile(r'^const char fcn_build_id\[\] = "([^"]*)";$', re.MULTILINE)


@pytest.mark.skipif(not all(path.exists() for path in CM3_ELFS.values())
                    or not CM3_BUILD_ID_SOURCE.exists(),
                    reason="no cm3 build (scripts/test-target.sh --build-only makes one)")
@pytest.mark.parametrize("name", list(CM3_ELFS))
def test_the_build_id_read_from_a_real_cm3_elf_is_the_one_its_build_generated(name):
    """The real bootloader and node: the id binary_build_id() reads from the ELF is the id the
    cm3 build generated for it (its fcn_build_id.c, which CMake writes at every build and every
    program links), a source independent of the ELF's bytes. The program prints the same symbol
    in its console line "build <id>", which the target tests compare with the tree's."""
    generated = _GENERATED_ID.search(CM3_BUILD_ID_SOURCE.read_text())
    assert generated is not None, CM3_BUILD_ID_SOURCE.read_text()
    found = results.binary_build_id(CM3_ELFS[name])
    assert results.BUILD_ID.match(found) and found != "unknown"
    assert found == generated[1]
