# SPDX-License-Identifier: MIT
"""bench/target.py in its --quick mode, on the cm3 build as it is (--no-build), into the test's
work directory: a result of the right schema, tied to the tree by every binary's and every
console's build id, whose stack, boot and size figures agree with each other, and in which no
figure outside "qemu" is a time (QEMU runs without -icount), and whose lib/boot objects, linked,
add up to that library's row in each program. And the refusal before anything is measured of a
program that is not the tree's build: node A's ELF or the faulting payload's ELF with another
build id, the faulting payload's raw bytes not its ELF's, an object file of lib/boot not its
member of the archive, or a link map missing. No figure is judged against a bound: the figures
are the node's, and the bench's own run is what this tests."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from fcn_tools import cm3node, elf, paths, qemu, results

#: pytest's limit for the tests of this file, above the bound of the runs they make.
pytestmark = [pytest.mark.target, pytest.mark.timeout(900)]

#: A bound, not a tolerance: a quick run takes 60 to 160 s of the host on the development laptop
#: (22 s of guest time in W1, the rest in W2, W3 and the QEMU loop), depending on its load.
BENCH_TIMEOUT_S = 600

#: The units a time is given in (fcn_tools.results' figures and distributions).
TIME_UNITS = {"s", "ms", "us", "µs", "ns", "min", "h"}
#: The words of a member's name that make it a time: a unit as the bench's data writes it in the
#: name (margin_bytes, w3_alive_s), or a word for a time. Not "min" and "h": "min" is the
#: minimum of every {"max", "min"} of bytes, and no name abbreviates hours to "h".
TIME_WORDS = (TIME_UNITS - {"min", "h"}) | {
    "sec", "secs", "second", "seconds", "minute", "minutes", "hour", "hours", "time", "times",
    "timing", "duration", "elapsed", "uptime", "latency", "wcet"}
#: The only members that may hold a time: the labelled figure of QEMU and its summary line.
QEMU_PATHS = (".qemu", ".summary.qemu")
#: Members whose names carry a time word but which are no figure of the node, by exact path:
#: the guest time that paces W1 and the alive lines the other runs wait for (config), the
#: provenance's clock time, and the note that says no figure is a time.
NOT_FIGURES = {".config.w1_guest_seconds", ".config.w2_alive_s", ".config.w2_confirmed_alive_s",
               ".config.w3_alive_s", ".provenance.generated_utc", ".host_timing_note"}


def _words(text: str) -> set[str]:
    return set(re.split(r"[^0-9a-zµ]+", text.lower())) - {""}


def time_units_outside_qemu(node, path: str = "") -> list[str]:
    """The members of a result that give a time anywhere but under .qemu and .summary.qemu (the
    one labelled figure of QEMU itself): a figure whose unit is a unit of time or per one (the
    summary's {"value", "unit"}), and a member whose name says it is a time (TIME_WORDS: the
    bench's data puts the unit in the name, peaks_bytes, so a bare number or a list named
    boot_duration_us is a time too), unless it is one of NOT_FIGURES."""
    found = []
    if path in QEMU_PATHS:
        return found
    if isinstance(node, dict):
        unit = node.get("unit")
        if isinstance(unit, str) and TIME_UNITS & _words(unit):
            found.append(f"{path}: {unit}")
        for key, value in node.items():
            member = f"{path}.{key}"
            if TIME_WORDS & _words(str(key)) and member not in NOT_FIGURES | set(QEMU_PATHS):
                found.append(f"{member}: named as a time")
            found += time_units_outside_qemu(value, member)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found += time_units_outside_qemu(value, f"{path}[{index}]")
    return found


def run_bench(out: Path, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(paths.REPO_ROOT / "bench" / "target.py"),
                           "--quick", "--out", str(out), "--allow-loaded", "--no-build"],
                          capture_output=True, text=True, timeout=BENCH_TIMEOUT_S, check=False,
                          cwd=paths.REPO_ROOT, env=env)


@pytest.fixture
def needs_qemu():
    """Skipped without QEMU, or failed with FCN_REQUIRE_TARGET=1, as the board fixture is."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)


def test_the_quick_run_writes_a_consistent_result(target_build, needs_qemu, workdir):
    out = workdir / "quick"
    done = run_bench(out)
    assert done.returncode == 0, f"exited {done.returncode}\n{done.stdout}\n{done.stderr}"
    assert (out / "target.png").stat().st_size > 0
    result = json.loads((out / "target.json").read_text())

    assert result["schema"] == "fcn.result/target/1"
    assert result["config"]["quick"] is True and result["config"]["runs"] == 1
    assert result["config"]["icount"] == "off"
    assert "no figure in this file is a time" in result["host_timing_note"]
    results.check_summary(result["summary"])

    # Provenance: every binary and every "build <id>" line is the tree's build.
    build = result["build"]
    assert build["tree"] == results.tree_build_id(result["provenance"])
    assert set(build["binaries"]) == {"fcn_boot_cm3", "fcn_node_cm3_a", "fcn_node_cm3_b",
                                      "payload_loop_a", "payload_fault_b", "fcn_flash"}
    assert {entry["build_id"] for entry in build["binaries"].values()} == {build["tree"]}
    assert build["binaries"]["fcn_node_cm3_a"]["build_id"] == \
        cm3node.elf_build_id(target_build["node_a.elf"])
    reported = build["reported"]
    # W1: boot and node; W2: two power-ons of boot and node; W3: four boots, three starts of the
    # faulting payload, one node; the loop: boot and payload.
    assert len(reported) == 2 + 4 + 8 + 2
    assert set(reported.values()) == {build["tree"]}
    assert sum("(payload)" in key for key in reported if key.startswith("W3 ")) == 3

    # No time anywhere but under "qemu", which says what it is.
    assert time_units_outside_qemu(result) == []

    # What a node alone on its modelled bus did not exercise is marked in the result itself, for
    # the tasks it concerns (docs/target.md, The CAN controller model and its UART1 wire).
    assert "the model acknowledges its frames" in result["not_exercised"]
    assert "alone on its modelled bus" in result["host_timing_note"]
    assert {task for task, entry in result["stacks"].items() if "not_exercised" in entry} == \
        {"can_rx", "diag", "flash"}
    assert all(entry["not_exercised"].startswith("deep paths not exercised: no bus")
               for entry in result["stacks"].values() if "not_exercised" in entry)
    assert "NOT of the node" in result["qemu"]["note"]
    assert result["qemu"]["instructions_per_virtual_us"]["n"] == len(result["qemu"]["loops"]) > 0

    # Stacks: every task, both methods, the margin as bench/target.py defines it.
    stacks = result["stacks"]
    assert list(stacks) == list(cm3node.TASK_STACKS)
    for task, entry in stacks.items():
        assert len(entry["runs"]) == 3  # one node run of each workload
        assert 0 < entry["peak_a_bytes"]["max"] <= entry["peak_b_bytes"]["max"] \
            < entry["configured_bytes"], (task, entry)
        assert all(0 <= d <= cm3node.STACK_TOLERANCE
                   for d in entry["b_minus_a_bytes"]["per_run"]), (task, entry)
        assert entry["margin_bytes"] == entry["configured_bytes"] - entry["max_peak_bytes"] - 64
        # The spread is per workload, never across two: one run of each here, so 0.
        assert set(entry["peak_a_bytes"]["by_workload"]) == {"W1", "W2", "W3"}
        assert all(found["spread"] == 0 for found in entry["peak_b_bytes"]["by_workload"].values())
    assert result["summary"]["method_b_minus_a_min"]["value"] >= 0
    smallest = result["smallest_margin"]
    assert smallest["margin_bytes"] == min(entry["margin_bytes"] for entry in stacks.values())
    assert result["summary"]["smallest_task_margin"]["bytes"]["value"] == smallest["margin_bytes"]
    # Exit status 0 above: no margin below 0 (one would have made it 5, EXIT_FINDINGS).
    assert result["margins_below_zero"] == [] == smallest["below_zero"]
    msp = result["msp"]
    assert msp["size_bytes"] == 4096
    assert 0 < msp["main_before_scheduler_peak_bytes"]["max"] < 4096
    assert 0 < msp["handler_peak_bytes"]["max"] < 4096

    # The node's counters: no log line or wire packet dropped, frames completed, each one a frame
    # the model sent at its first attempt (a lone node the model acknowledges). Each run's stop
    # can fall inside a pass, between a TX_DONE's count and the copy of the model's count: done
    # may lead by up to a pass's completions (cm3node.read_can_stats).
    counters = result["counters"]
    assert counters["log"]["dropped_lines"]["max"] == 0
    assert counters["can"]["wire_tx_dropped"]["max"] == 0
    assert min(counters["can"]["done"]["per_run"]) > 0
    can = counters["can"]
    runs = list(zip(can["done"]["per_run"], can["model_tx_frames"]["per_run"], strict=True))
    assert all(0 <= done - model <= cm3node.CAN_TX_MAILBOXES for done, model in runs), runs
    assert counters["can"]["tx_attempts_failed"]["max"] == 0

    # The bootloader's peak in each case, and the boot records of every start.
    cases = result["bootloader"]["cases"]
    assert set(cases) == {"factory adopt", "confirmed", "trial", "rollback"}
    assert all(0 < entry["max"] < result["bootloader"]["stack_bytes"] for entry in cases.values())
    records = [(r["workload"], r["reset_cause"], r["case"], r["slot"], r["mode"], r["attempt"],
                r["event"], r["vtor_at_entry"]) for r in result["boot_records"]]
    assert records == [
        ("W1", "POWER_ON", "factory adopt", "A", "confirmed", 0, "adopt", "0x21002100"),
        ("W2", "POWER_ON", "trial", "B", "trial", 1, "none", "0x21102100"),
        ("W2", "POWER_ON", "confirmed", "B", "confirmed", 0, "none", "0x21102100"),
        ("W3", "POWER_ON", "trial", "B", "trial", 1, "none", "0x21102100"),
        ("W3", "IMAGE_FAULT", "trial", "B", "trial", 2, "none", "0x21102100"),
        ("W3", "IMAGE_FAULT", "trial", "B", "trial", 3, "none", "0x21102100"),
        ("W3", "IMAGE_FAULT", "rollback", "A", "confirmed", 0, "rollback", "0x21002100")]

    # Sizes: the regions against their sizes in the memory map (docs/target.md).
    regions = result["regions"]
    assert regions["boot"]["budget_bytes"] == 64 * 1024
    assert 0 < regions["boot"]["used_bytes"] < regions["boot"]["budget_bytes"]
    for entry in regions["ram"].values():
        assert entry["budget_bytes"] == 130816 and 0 < entry["used_bytes"] < 130816
    for name, entry in regions["slot"].items():
        assert entry["budget_bytes"] == 1024 * 1024 - 256
        assert entry["used_bytes"] == target_build[f"node_{name[-1]}"].stat().st_size
    node_a = result["sizes"]["fcn_node_cm3_a"]
    assert node_a["libraries"]["libfreertos_kernel.a"]["text"] > 0
    # Every byte of each allocated section counted once: the libraries, the merged strings (in
    # a row of their own) and the fill add up to size -A's section sizes.
    assert node_a["merged_sections"]["bytes"] > 0
    for name in ("fcn_boot_cm3", "fcn_node_cm3_a", "fcn_node_cm3_b"):
        sizes = result["sizes"][name]
        for output, entry in sizes["map_output_sections"].items():
            assert entry["counted"] == entry["size"] == sizes["size_a"][output]["size"], output
        libraries = sum(sum(kinds.values()) for kinds in sizes["libraries"].values())
        assert libraries + sizes["merged_sections"]["bytes"] + sizes["fill_bytes"] == \
            sum(entry["size"] for entry in sizes["map_output_sections"].values())

    # lib/boot's objects one by one: compiled (size of each object file), and linked into each
    # program, where they add up to libfcn_boot.a's row of that program.
    objects = result["sizes"]["lib_boot_objects"]
    assert objects["archive"] == "lib/boot/libfcn_boot.a"
    assert set(objects["compiled"]) == {"boot.c.obj", "boot_writer.c.obj"}
    assert all(entry["text"] > 0 and entry["data"] == entry["bss"] == 0
               for entry in objects["compiled"].values())
    assert set(objects["linked"]) == {"fcn_boot_cm3", "fcn_node_cm3_a", "fcn_node_cm3_b"}
    for name, linked in objects["linked"].items():
        assert set(linked) == set(objects["compiled"]), name
        row = result["sizes"][name]["libraries"]["libfcn_boot.a"]
        assert {kind: sum(entry[kind] for entry in linked.values()) for kind in row} == row, name
    assert result["summary"]["lib_boot_object_text_compiled"] == {
        member: {"value": entry["text"], "unit": "bytes"}
        for member, entry in objects["compiled"].items()}


def test_the_time_check_finds_a_time_however_the_result_writes_it():
    """The check of the test above, on a result with a time written each way the bench's data
    could: a figure with a unit of time, a member named as a time (the data puts its units in
    the names), a "qemu" member that is not the top-level one; and the members it allows."""
    clean = {"config": {"w1_guest_seconds": 60, "w3_alive_s": 4}, "host_timing_note": "no time",
             "provenance": {"generated_utc": "2026-12-03T00:00:00Z"},
             "stacks": {"flash": {"margin_bytes": 600, "peak_a_bytes": {"max": 1, "min": 0}}},
             "qemu": {"loop_us": 5, "figure": {"value": 1, "unit": "µs"}},
             "summary": {"qemu": {"x": {"value": 1, "unit": "instructions/µs (QEMU)"}},
                         "peak": {"value": 1, "unit": "bytes"}}}
    assert time_units_outside_qemu(clean) == []
    timed = [
        ({"msp": {"main": {"value": 1.2, "unit": "ms"}}}, [".msp.main: ms"]),
        ({"boot": {"boot_duration_us": 830}}, [".boot.boot_duration_us: named as a time"]),
        ({"node": [{"uptime_s": 60.4}]}, [".node[0].uptime_s: named as a time"]),
        ({"flash": {"confirm_ms_per_run": [5001]}},
         [".flash.confirm_ms_per_run: named as a time"]),
        ({"stacks": {"qemu": {"value": 3.1, "unit": "ms"}}}, [".stacks.qemu: ms"]),
        ({"summary": {"boot": {"qemu": {"value": 9, "unit": "us"}}}},
         [".summary.boot.qemu: us"]),
        ({"config": {"w1_elapsed": 61}}, [".config.w1_elapsed: named as a time"])]
    for result, found in timed:
        assert time_units_outside_qemu({**clean, **result}) == found, result


def _stale_build_root(target_build, root: Path, stale: str) -> Path:
    """A build root with the cm3 build's programs, their link maps, lib/boot's archive and object
    files and the flash tool, one of them stale: node A's ELF or the faulting payload's ELF
    carrying another build id (its fcn_build_id's first 40 characters, the commit, made 'f's),
    the faulting payload's raw bytes changed, an object file of lib/boot changed (no longer its
    member of the archive), or node B's link map missing. The stale file."""
    boot_dir = paths.build_root() / "cm3" / "lib" / "boot"
    sources = {
        paths.cm3_boot_binary(): root / "cm3" / "platform" / "cm3" / "fcn_boot_cm3.elf",
        paths.cm3_boot_binary().with_suffix(".map"): (root / "cm3" / "platform" / "cm3"
                                                      / "fcn_boot_cm3.map"),
        paths.flash_tool_binary(): root / "release" / "bin" / "fcn_flash",
    }
    for source in (boot_dir / "libfcn_boot.a",
                   *(boot_dir / "CMakeFiles" / "fcn_boot.dir").glob("*.obj")):
        sources[source] = root / "cm3" / source.relative_to(paths.build_root() / "cm3")
    for slot in ("a", "b"):
        for suffix in (".elf", ".bin", ".map"):
            sources[paths.cm3_node(slot, suffix)] = (root / "cm3" / "node"
                                                     / f"fcn_node_cm3_{slot}{suffix}")
    for kind, slot in (("loop", "a"), ("fault", "b")):
        for suffix in (".elf", ".bin"):
            sources[paths.cm3_payload(kind, slot, suffix)] = (
                root / "cm3" / "payloads" / f"payload_{kind}_{slot}{suffix}")
    for source, target in sources.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    if stale == "node B map":
        missing = root / "cm3" / "node" / "fcn_node_cm3_b.map"
        missing.unlink()
        return missing
    if stale == "lib/boot object":
        program = root / "cm3" / "lib" / "boot" / "CMakeFiles" / "fcn_boot.dir" / "boot.c.obj"
        data = bytearray(program.read_bytes())
        data[-1] ^= 0xFF
        program.write_bytes(bytes(data))
        return program
    if stale == "fault payload raw":
        raw = root / "cm3" / "payloads" / "payload_fault_b.bin"
        data = bytearray(raw.read_bytes())
        data[-1] ^= 0xFF
        raw.write_bytes(bytes(data))
        return raw
    program = (root / "cm3" / "node" / "fcn_node_cm3_a.elf" if stale == "node A ELF"
               else root / "cm3" / "payloads" / "payload_fault_b.elf")
    image = elf.read(program)
    symbol = image.symbol("fcn_build_id")
    section = image.section_at(symbol.value, symbol.size)
    at = section.offset + symbol.value - section.addr
    data = bytearray(program.read_bytes())
    data[at:at + 40] = b"f" * 40
    program.write_bytes(bytes(data))
    assert results.binary_build_id(program).startswith("f" * 40)
    return program


@pytest.mark.parametrize("stale, status, refusal", [
    ("node A ELF", results.EXIT_BUILD_MISMATCH, "fcn_node_cm3_a ({path}) is build " + "f" * 40),
    ("fault payload ELF", results.EXIT_BUILD_MISMATCH,
     "payload_fault_b ({path}) is build " + "f" * 40),
    ("fault payload raw", results.EXIT_BUILD_MISMATCH, "{path} is not the loaded bytes of"),
    ("lib/boot object", results.EXIT_BUILD_MISMATCH, "{path} is not the member boot.c.obj of "),
    # A missing file of the build: status 1, as for a missing ELF (no result written).
    ("node B map", 1, "no result written: {path} not found")])
def test_a_stale_program_is_refused_before_anything_is_measured(target_build, needs_qemu,
                                                                workdir, stale, status, refusal):
    root = workdir / "build"
    path = _stale_build_root(target_build, root, stale)
    out = workdir / "out"
    env = {**os.environ, "FCN_BUILD_ROOT": str(root)}
    env.pop("FCN_BOOT_CM3", None)
    env.pop("FCN_FLASH_TOOL", None)
    done = run_bench(out, env)
    assert done.returncode == status, f"{done.stdout}\n{done.stderr}"
    assert refusal.format(path=path) in done.stderr, done.stderr
    # Refused before the first run: no QEMU started, no work directory, no result.
    assert "run 1 of" not in done.stdout
    assert not (root / "bench").exists()
    assert not (out / "target.json").exists()
