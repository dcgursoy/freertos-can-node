"""The analysis of bench/target.py, on constructed inputs and on a console the bootloader and the
node really printed: every start is put in its case with its reset cause, the bootloader's stack
peak and the image's hand-off and VTOR at entry; the link map is summed per library from the
memory map only (not the discarded input sections), each byte once, the mergeable strings in a
row of their own, and a map that is not its ELF's is refused; the margin is configured - maximum
peak over every run of both methods - 64 B, the spread is per workload, and a run whose
configured bytes differ, whose mirror has no BMS_TaskStats of a task, or whose methods A and B
disagree, is refused; the QEMU figure is instructions over timer 0's
microseconds; the summary has a unit for every figure and no unit of time outside "qemu"; and a
raw payload that is not its ELF's loaded bytes is refused. lib/boot's objects are given one by
one, compiled and linked, from object files tied to the archive the link maps name (an object
that is not its archive member, or an archive newer than an ELF linked from it, is refused), and
a missing link map refuses the bench before anything is measured. A heap that heap_4 never set
up has no minimum ever free in the result, and the result's note does not begin with the POSIX
port's sentence."""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys

import pytest

from fcn_tools import cm3node, elf, paths, results


def _load(name: str):
    path = paths.REPO_ROOT / "bench" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"bench_{name}", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module      # dataclasses look their module up by name
    spec.loader.exec_module(module)
    return module


bench = _load("target")

BUILD = "183561ef52c359c3e3c8c0890cefa4685216d931-dirty-f5332c17829d"

#: W3 as the consoles printed it (bench work directory, W3 run 1), with the lines the analysis
#: does not read left out and the tails it does not read cut: three trials of the faulting
#: payload, then the rollback to node A.
W3_CONSOLE = f"""\
[0.000452] I boot: fcn_boot 0.1.0 starting: reset cause POWER_ON
[0.002270] I boot: build {BUILD}
[0.009510] I boot: select: slot B as a trial, attempt 1 of 3, image 2.0.0
[0.010780] I boot: stack peak 1212 of 8192 bytes
[0.000174] I payload: payload fault (linked for slot B): entry VTOR 0x21102100
[0.000180] I payload: payload fault: build {BUILD}
[0.001718] I payload: payload fault: hand-off slot B trial attempt 1, image 2.0.0, event none; \
reset cause POWER_ON
[0.001882] I payload: payload fault: an undefined instruction
[0.000193] I boot: fcn_boot 0.1.0 starting: reset cause IMAGE_FAULT
[0.001417] I boot: build {BUILD}
[0.008276] I boot: select: slot B as a trial, attempt 2 of 3, image 2.0.0
[0.009532] I boot: stack peak 1212 of 8192 bytes
[0.000005] I payload: payload fault (linked for slot B): entry VTOR 0x21102100
[0.000011] I payload: payload fault: build {BUILD}
[0.000544] I payload: payload fault: hand-off slot B trial attempt 2, image 2.0.0, event none; \
reset cause IMAGE_FAULT
[0.000201] I boot: fcn_boot 0.1.0 starting: reset cause IMAGE_FAULT
[0.001566] I boot: build {BUILD}
[0.011420] W boot: select: rolled back: the trial in slot B used its 3 attempts
[0.011607] I boot: select: slot A, the confirmed image, image 1.0.0
[0.013349] I boot: stack peak 1376 of 8192 bytes
[0.000306] I main: fcn_node 0.1.0 starting (FreeRTOS V11.3.3)
[0.001690] I main: build {BUILD}
[0.002011] I main: linked for slot A: vector table 0x21002100, entry VTOR 0x21002100
[0.002441] I main: reset cause IMAGE_FAULT
[0.003110] I main: hand-off slot A confirmed attempt 0, image 1.0.0, event rollback
[0.007615] I main: scheduler starting
[4.000100] I app: alive: 4 s, 1 frames
"""


def test_the_starts_of_a_console_are_its_cases_with_their_facts():
    starts = bench.parse_starts(W3_CONSOLE)
    assert [(s.cause, s.case, s.boot_peak, s.boot_stack) for s in starts] == [
        ("POWER_ON", "trial", 1212, 8192), ("IMAGE_FAULT", "trial", 1212, 8192),
        ("IMAGE_FAULT", "rollback", 1376, 8192)]
    assert starts[0].image == {
        "program": "payload fault", "linked_for_slot": "B", "vtor_at_entry": "0x21102100",
        "reset_cause": "POWER_ON",
        "handoff": {"slot": "B", "mode": "trial", "attempt": 1, "image": "2.0.0",
                    "event": "none"}}
    assert starts[2].image == {
        "program": "node", "linked_for_slot": "A", "vtor_at_entry": "0x21002100",
        "reset_cause": "IMAGE_FAULT",
        "handoff": {"slot": "A", "mode": "confirmed", "attempt": 0, "image": "1.0.0",
                    "event": "rollback"}}
    # The rollback's warning is the bootloader's, not the node's: no trouble in the node's part.
    assert all(not s.fatal and not s.trouble for s in starts)
    # The faulting payload's build lines are read as the node's are: W3 ties it to the tree.
    assert bench.build_lines(W3_CONSOLE) == [("boot", BUILD), ("payload", BUILD)] * 2 + [
        ("boot", BUILD), ("main", BUILD)]


def test_the_kept_starts_carry_no_time_stamp():
    """lib/log's stamps are QEMU's times: the trouble and FATAL lines are kept without them."""
    console = (W3_CONSOLE + "[     4.100000] W app: a warning\n"
               "[     4.200000] FATAL app: an assert\n")
    kept = bench.summarise_starts(console)
    assert kept[2]["trouble"] == ["W app: a warning", "FATAL app: an assert"]
    assert kept[2]["fatal"] == ["FATAL app: an assert"]
    assert "4.100000" not in repr(kept) and "4.200000" not in repr(kept)


@pytest.mark.parametrize("select, case", [
    (["adopted the image in slot A as the confirmed image"], "factory adopt"),
    (["slot B as a trial, attempt 1 of 3, image 2.0.0"], "trial"),
    (["slot B, the confirmed image, image 2.0.0"], "confirmed"),
    (["rolled back: the trial in slot B used its 3 attempts",
      "slot A, the confirmed image, image 1.0.0"], "rollback"),
    ([], "nothing started")])
def test_each_select_line_is_one_case(select, case):
    assert bench._case(select) == case


LINK_MAP = """\
Discarded input sections

 .text.uds_busy
                0x00000000       0x14 lib/uds/libfcn_uds.a(uds.c.obj)

Linker script and memory map

LOAD platform/cm3/CMakeFiles/fcn_cm3_startup.dir/cm3_startup.c.obj

.vectors        0x21002100       0xc0
 *(.vectors)
 .vectors       0x21002100       0xc0 platform/cm3/CMakeFiles/fcn_cm3_startup.dir/cm3_startup.c.obj

.text           0x210021c0      0x178
 .text.uds_service_sid
                0x210021c0       0x18 lib/uds/libfcn_uds.a(uds.c.obj)
 .text.app_start
                0x210021d8      0x100 app/libfcn_app.a(app.c.obj)
 .rodata.app_start.str1.1
                0x210022d8       0x50 app/libfcn_app.a(app.c.obj)
                                 0x30 (size before relaxing)
 .rodata.uds_service_name.str1.1
                0x21002328       0x20 lib/uds/libfcn_uds.a(uds.c.obj)
 .rodata.s_table
                0x21002328        0x8 lib/uds/libfcn_uds.a(uds.c.obj)
                0x21002328                s_table
 .rodata.TAG    0x21002330        0x5 lib/uds/libfcn_uds.a(uds.c.obj)
 *fill*         0x21002335        0x3
 .text          0x21002338        0x0 app/libfcn_app.a(app.c.obj)

.bss            0x20000060      0x190 load address 0x21011b00
                0x20000060                        . = ALIGN (0x4)
 .bss.s_entry   0x20000060       0x10 platform/cm3/CMakeFiles/fcn_cm3_startup.dir/cm3_startup.c.obj
 .bss.s_stacks.2
                0x20000070      0x180 app/libfcn_app.a(app.c.obj)

.debug_info     0x00000000     0x9999
 .debug_info    0x00000000     0x9999 app/libfcn_app.a(app.c.obj)
"""
#: What `size -A` gives for the program of LINK_MAP.
LINK_MAP_SECTIONS = {".vectors": {"size": 0xc0, "addr": 0x21002100},
                     ".text": {"size": 0x178, "addr": 0x210021c0},
                     ".bss": {"size": 0x190, "addr": 0x20000060}}


def test_the_link_map_is_summed_per_library_from_the_memory_map_only(tmp_path):
    path = tmp_path / "node.map"
    path.write_text(LINK_MAP)
    zero = {"text": 0, "rodata": 0, "data": 0, "bss": 0, "other": 0}
    link = bench.library_sizes(path)
    assert link["libraries"] == {
        "libfcn_app.a": {**zero, "text": 0x100, "bss": 0x180},
        "libfcn_uds.a": {**zero, "text": 0x18, "rodata": 0x8 + 0x5},  # not the discarded 0x14
        "fcn_cm3_startup (objects)": {**zero, "rodata": 0xc0, "bss": 0x10}}
    assert list(link["libraries"])[0] == "libfcn_app.a"  # the largest .text first
    # The two mergeable string sections are one row: the bytes after merging, held by the first
    # (0x50), not their sizes before merging (0x30 + 0x20; the second is listed at the address
    # the next input starts at): no library is given them.
    assert (link["merged"]["bytes"], link["merged"]["input_sections"]) == (0x50, 2)
    assert link["fill"] == 3
    assert link["output_sections"] == {".vectors": {"size": 0xc0, "counted": 0xc0},
                                       ".text": {"size": 0x178, "counted": 0x178},
                                       ".bss": {"size": 0x190, "counted": 0x190}}
    bench.check_link_map("node", link, LINK_MAP_SECTIONS)


def test_the_objects_of_a_library_are_its_row_object_by_object(tmp_path):
    """library_sizes()'s per-object rows count by the library's rules (the mergeable strings go
    to the merged row, not to an object) and add up to the library's row."""
    path = tmp_path / "node.map"
    path.write_text(LINK_MAP.replace(
        " .rodata.TAG    0x21002330        0x5 lib/uds/libfcn_uds.a(uds.c.obj)",
        " .rodata.TAG    0x21002330        0x5 lib/uds/libfcn_uds.a(uds_names.c.obj)"))
    link = bench.library_sizes(path, objects_of=("libfcn_uds.a",))
    zero = dict.fromkeys(bench.KINDS, 0)
    assert link["objects"] == {"libfcn_uds.a": {"uds.c.obj": {**zero, "text": 0x18, "rodata": 0x8},
                                                "uds_names.c.obj": {**zero, "rodata": 0x5}}}
    row = link["libraries"]["libfcn_uds.a"]
    assert {kind: sum(entry[kind] for entry in link["objects"]["libfcn_uds.a"].values())
            for kind in bench.KINDS} == row
    # By default the objects of lib/boot only, which this map does not link.
    assert bench.library_sizes(path)["objects"] == {}


def test_a_link_map_that_is_not_its_elf_s_or_counts_a_byte_twice_is_refused(tmp_path):
    path = tmp_path / "node.map"
    path.write_text(LINK_MAP)
    link = bench.library_sizes(path)
    other = {**LINK_MAP_SECTIONS, ".text": {"size": 0x17c, "addr": 0x210021c0}}
    with pytest.raises(bench.Refused, match=r"gives \.text 376 bytes, size -A 380: the map is not"):
        bench.check_link_map("node", link, other)
    # Counted at its size before merging, the second string section would add 0x20 to .text.
    twice = {**link, "output_sections": {**link["output_sections"],
                                         ".text": {"size": 0x178, "counted": 0x178 + 0x20}}}
    with pytest.raises(bench.Refused, match="counted twice or not at all"):
        bench.check_link_map("node", twice, LINK_MAP_SECTIONS)


CM3_NODE_MAP = (paths.cm3_node("a", ".elf"), paths.cm3_node("a", ".map"))


@pytest.mark.skipif(not all(path.exists() for path in CM3_NODE_MAP)
                    or shutil.which("arm-none-eabi-size") is None,
                    reason="no cm3 build or no arm-none-eabi-size (scripts/test-target.sh "
                           "--build-only makes the build)")
def test_the_real_link_map_counts_each_byte_of_its_elf_once():
    """The node's map (-fdata-sections: dozens of mergeable string sections) against its ELF's
    `size -A`: every allocated output section counted exactly, the strings in their own row."""
    program, map_path = CM3_NODE_MAP
    link = bench.library_sizes(map_path)
    bench.check_link_map("fcn_node_cm3_a", link, bench.size_a(program))
    assert link["merged"]["input_sections"] > 10 and link["merged"]["bytes"] > 0
    assert link["libraries"]["libfreertos_kernel.a"]["text"] > 0


# ------------------------------------------------------------------------------ the stacks


def node_run(run: int, a: dict, b: dict, configured: int = 2044, msp=(832, 224)) -> dict:
    counters = {key: 0 for key in cm3node.NodeCounters.__dataclass_fields__}
    counters.update(heap_total=16384, log_lines=10, can_done=100 + run)
    return {"run": run, "power_ons": [], "node": {
        "stacks_b": {task: {"address": 0, "configured": 1020 if task == "IDLE" else configured,
                            "peak": b[task]} for task in cm3node.TASK_STACKS},
        "msp": {"size": 4096, "main_peak": msp[0], "handler_peak": msp[1]},
        "counters": counters,
        "mirror": {"stacks_a": a, "frames": 1, "bad_blocks": 0, "unknown_frames": 0,
                   "boot_info": [], "node_info": []}}}


def peaks(value: int, **other: int) -> dict:
    return {task: other.get(task, value) for task in cm3node.TASK_STACKS}


def test_the_margin_is_configured_less_the_highest_peak_of_both_methods_less_64():
    workloads = {"W1": {"runs": [node_run(1, peaks(300, flash=1000), peaks(300, flash=1020)),
                                 node_run(2, peaks(300, flash=1300), peaks(300, flash=1340))]},
                 "W2": {"runs": [node_run(1, peaks(200, health=900), peaks(232, health=956))]}}
    stacks = bench.stacks_of(workloads)
    flash = stacks["flash"]
    assert flash["runs"] == ["W1 run 1", "W1 run 2", "W2 run 1"]
    # The spread is per workload: W1's two runs differ by 300; W1 and W2 are never pooled.
    assert flash["peak_a_bytes"] == {
        "per_run": [1000, 1300, 200], "max": 1300, "min": 200,
        "by_workload": {"W1": {"max": 1300, "min": 1000, "spread": 300},
                        "W2": {"max": 200, "min": 200, "spread": 0}}}
    assert stacks["health"]["peak_b_bytes"]["by_workload"]["W2"] == {"max": 956, "min": 956,
                                                                     "spread": 0}
    assert flash["peak_b_bytes"]["max"] == 1340
    assert flash["b_minus_a_bytes"] == {"per_run": [20, 40, 32], "min": 20, "max": 40}
    assert flash["a_and_b_agree"]
    assert flash["max_peak_bytes"] == 1340
    assert flash["margin_bytes"] == 2044 - 1340 - 64
    assert stacks["IDLE"]["margin_bytes"] == 1020 - 300 - 64
    assert stacks["health"]["margin_bytes"] == 2044 - 956 - 64

    summary = bench.summary_of({**_rest(workloads), "stacks": stacks})
    assert summary["smallest_task_margin"]["bytes"]["value"] == 640
    assert summary["smallest_task_margin"]["task_index"]["value"] == \
        list(cm3node.TASK_STACKS).index("flash")
    # The largest B - A of any task in any run: health's 956 - 900; the smallest, 0.
    assert summary["method_b_minus_a_max"]["value"] == 56
    assert summary["method_b_minus_a_min"]["value"] == 0
    bench.check_methods(stacks)
    # The tasks whose deep paths need a bus are marked, and only they.
    assert {task for task, entry in stacks.items() if "not_exercised" in entry} == \
        {"can_rx", "diag", "flash"}
    assert all(entry["not_exercised"].startswith("deep paths not exercised: no bus")
               for task, entry in stacks.items() if "not_exercised" in entry)


def test_a_margin_below_zero_is_kept_as_it_is():
    workloads = {"W1": {"runs": [node_run(1, peaks(300, flash=2000), peaks(300, flash=2040))]}}
    assert bench.stacks_of(workloads)["flash"]["margin_bytes"] == 2044 - 2040 - 64 < 0


def _data(workloads: dict) -> dict:
    """A result's data as measure() puts it together, from `workloads`."""
    data = {**_rest(workloads), "stacks": bench.stacks_of(workloads)}
    data["margins_below_zero"] = bench.margins_below_zero(data)
    return data


def test_every_margin_below_zero_is_a_finding_the_task_s_the_msp_s_and_the_bootloader_s():
    fine = _data({"W1": {"runs": [node_run(1, peaks(300), peaks(300))]}})
    assert fine["margins_below_zero"] == []
    # flash 2044 - 2040 - 64 and the main stack 4096 - 4040 - 64; W3_CONSOLE's bootloader
    # peaks are far below its 8192 bytes.
    data = _data({"W1": {"runs": [node_run(1, peaks(300, flash=2000), peaks(300, flash=2040),
                                           msp=(4040, 224))]}})
    assert data["margins_below_zero"] == [{"stack": "task flash", "margin_bytes": -60},
                                          {"stack": "MSP", "margin_bytes": -8}]
    data["bootloader"]["cases"]["trial"]["margin_bytes"] = -4
    assert bench.margins_below_zero(data)[-1] == {"stack": "bootloader trial",
                                                  "margin_bytes": -4}


def _main_with(monkeypatch, tmp_path, data: dict) -> int:
    """bench.main() of a --quick run into tmp_path whose measure() gives `data`: no QEMU, no
    build, no provenance; what is left is main()'s own handling of the result."""
    monkeypatch.setattr(bench.qemu, "available", lambda: True)
    monkeypatch.setattr(bench.results, "check_load", lambda *args: None)
    monkeypatch.setattr(bench.results, "require_tree_build", lambda *args: None)
    monkeypatch.setattr(bench, "prepare_programs",
                        lambda build: bench.Programs({}, {}, "none: a test"))
    monkeypatch.setattr(bench, "check_payloads", lambda programs: None)
    monkeypatch.setattr(bench, "check_objects", lambda programs: None)
    monkeypatch.setattr(bench, "measure", lambda programs, args: (data, {}))
    monkeypatch.setattr(bench, "config_of", lambda args, programs: {})
    monkeypatch.setattr(bench, "plot", lambda result, path: path.write_bytes(b""))

    def write_result(name, data, summary, config, out, **options):
        out.mkdir(parents=True, exist_ok=True)
        path = out / f"{name}.json"
        path.write_text(json.dumps({"summary": summary, "options": {
            key: options[key] for key in ("preamble", "timing_note")}, **data}))
        return path

    monkeypatch.setattr(bench.results, "write_result", write_result)
    return bench.main(["--quick", "--out", str(tmp_path), "--no-build"])


def test_a_margin_below_zero_writes_the_result_and_exits_with_the_findings_status(
        monkeypatch, tmp_path, capsys):
    fine = _data({"W1": {"runs": [node_run(1, peaks(300), peaks(300))]}})
    assert _main_with(monkeypatch, tmp_path / "fine", fine) == 0
    assert "FINDING" not in capsys.readouterr().err
    negative = _data({"W1": {"runs": [node_run(1, peaks(300, flash=2000),
                                               peaks(300, flash=2040), msp=(4040, 224))]}})
    assert _main_with(monkeypatch, tmp_path / "negative", negative) == bench.EXIT_FINDINGS == 5
    written = json.loads((tmp_path / "negative" / "target.json").read_text())
    assert written["margins_below_zero"] == negative["margins_below_zero"]
    # The note begins with the target's own sentence, not the POSIX port's (HOST_TIMING_NOTE).
    assert written["options"] == {"preamble": bench.PREAMBLE, "timing_note": bench.TIMING_NOTE}
    assert "POSIX" not in bench.PREAMBLE and "Cortex-M3" in bench.PREAMBLE
    assert not bench.PREAMBLE.startswith(results.HOST_TIMING_NOTE[:40])
    assert (tmp_path / "negative" / "target.png").exists()
    assert "FINDING: margin below 0 for task flash (-60 B), MSP (-8 B)" in capsys.readouterr().err


def test_a_method_b_below_a_or_far_above_it_is_marked_and_refused():
    agree = {"W1": {"runs": [node_run(1, peaks(300), peaks(300 + 64))]}}
    bench.check_methods(bench.stacks_of(agree))
    # sensor's B below its A in the second run only: B read another task's stack, say.
    below = {"W1": {"runs": [node_run(1, peaks(300), peaks(300)),
                             node_run(2, peaks(300, sensor=292), peaks(300, sensor=260))]}}
    above = {"W1": {"runs": [node_run(1, peaks(300), peaks(300 + 68))]}}
    stacks = bench.stacks_of(below)
    assert not stacks["sensor"]["a_and_b_agree"] and stacks["can_rx"]["a_and_b_agree"]
    with pytest.raises(bench.Refused, match=r"disagree .*: sensor W1 run 2: A 292, B 260$"):
        bench.check_methods(stacks)
    # The summary keeps the negative end, which a maximum alone would hide.
    summary = bench.summary_of({**_rest(below), "stacks": stacks})
    assert summary["method_b_minus_a_min"]["value"] == -32
    assert summary["method_b_minus_a_max"]["value"] == 0
    assert not bench.stacks_of(above)["can_rx"]["a_and_b_agree"]
    with pytest.raises(bench.Refused, match="can_rx W1 run 1: A 300, B 368"):
        bench.check_methods(bench.stacks_of(above))


def test_runs_that_disagree_on_a_stack_s_size_or_lack_task_stats_are_refused():
    sizes = {"W1": {"runs": [node_run(1, peaks(300), peaks(300)),
                             node_run(2, peaks(300), peaks(300), configured=2040)]}}
    with pytest.raises(bench.Refused, match="configured bytes differ"):
        bench.stacks_of(sizes)
    a = peaks(300)
    del a["diag"]
    missing = {"W1": {"runs": [node_run(1, a, peaks(300))]}}
    with pytest.raises(bench.Refused, match=r"diag: no BMS_TaskStats .*W1 run 1"):
        bench.stacks_of(missing)


def test_a_heap_never_set_up_has_no_minimum_and_one_set_up_has_heap_4_s_own():
    never = {"W1": {"runs": [node_run(1, peaks(300), peaks(300))]}}
    heap = bench.counters_of(never)["heap"]
    # The counters as read are kept; no figure stands in for the minimum heap_4 never had.
    assert heap["set_up"] == [False] and heap["set_up_in_runs"] == 0
    assert heap["minimum_ever_free_bytes_read"]["max"] == 0
    assert heap["heap_bytes"]["max"] == 16384
    assert heap["minimum_ever_free_bytes"] is None
    summary = bench.summary_of({**_rest(never), "stacks": bench.stacks_of(never)})
    results.check_summary(summary)
    assert "heap_minimum_ever_free" not in summary
    assert summary["heap_set_up_in_runs"] == {"value": 0, "unit": "runs"}

    # Two runs set it up, one did not: heap_4's own readings of those two, and their minimum.
    runs = [node_run(n, peaks(300), peaks(300)) for n in (1, 2, 3)]
    runs[0]["node"]["counters"].update(heap_set_up=True, heap_minimum_ever_free=12000)
    runs[2]["node"]["counters"].update(heap_set_up=True, heap_minimum_ever_free=11000)
    used = {"W1": {"runs": runs}}
    heap = bench.counters_of(used)["heap"]
    assert heap["set_up"] == [True, False, True] and heap["set_up_in_runs"] == 2
    assert heap["minimum_ever_free_bytes"]["per_run"] == [12000, 11000]
    summary = bench.summary_of({**_rest(used), "stacks": bench.stacks_of(used)})
    results.check_summary(summary)
    assert summary["heap_minimum_ever_free"] == {"value": 11000, "unit": "bytes"}
    assert summary["heap_set_up_in_runs"] == {"value": 2, "unit": "runs"}


# ---------------------------------------------------------------------- QEMU and the summary


def test_the_qemu_figure_is_instructions_per_microsecond_of_timer_0():
    # 40,000,000 instructions in 25,000,000 counts (1 s of a 25 MHz timer): 40 per µs.
    loops = [{"instructions": 40_000_000, "timer0_counts": 25_000_000},
             {"instructions": 40_000_000, "timer0_counts": 20_000_000},
             {"instructions": 40_000_000, "timer0_counts": 10_000_000}]
    figure = bench.qemu_of(loops)
    assert figure["median_instructions_per_virtual_us"] == 50.0
    assert figure["instructions_per_virtual_us"]["n"] == 3
    assert figure["times_a_25_mhz_m3_at_most"] == 2.0
    assert "NOT of the node" in figure["note"]
    assert bench.qemu_of(loops[:2])["median_instructions_per_virtual_us"] == 45.0


def _rest(workloads: dict) -> dict:
    """The members of a result besides the stacks, from `workloads`: the bootloader's cases,
    the regions and the QEMU figure, as measure() puts them together."""
    for workload in workloads.values():
        for run in workload["runs"]:
            run["power_ons"] = [bench.summarise_starts(W3_CONSOLE)]
    region = {"used_bytes": 1, "budget_bytes": 2, "share": 0.5}
    row = {**dict.fromkeys(bench.KINDS, 0), "text": 3000}
    objects = {"compiled": {"boot.c.obj": {"text": 3735, "data": 0, "bss": 0}},
               "linked": {"fcn_boot_cm3": {"boot.c.obj": row}}}
    return {"workloads": workloads, "msp": bench.msp_of(workloads),
            "counters": bench.counters_of(workloads),
            "bootloader": bench.bootloader_of(workloads),
            "regions": {"boot": region, "ram": {"fcn_node_cm3_a": region},
                        "slot": {"fcn_node_cm3_a": region}},
            "sizes": {bench.OBJECTS_MEMBER: objects},
            "qemu": bench.qemu_of([{"instructions": 40, "timer0_counts": 25}])}


#: The units of the summary; only "qemu" may give one per a unit of time.
UNITS = {"bytes", "index", "runs", "lines"}


def _units(node, path: str = "") -> list[tuple[str, str]]:
    if "unit" in node:
        return [(path, node["unit"])]
    return [found for key, value in node.items() for found in _units(value, f"{path}.{key}")]


def test_the_summary_gives_every_figure_a_unit_and_no_time_outside_qemu():
    workloads = {"W1": {"runs": [node_run(1, peaks(300), peaks(300))]}}
    data = {**_rest(workloads), "stacks": bench.stacks_of(workloads)}
    summary = bench.summary_of(data)
    results.check_summary(summary)
    units = _units(summary)
    assert {unit for path, unit in units if not path.startswith(".qemu.")} <= UNITS
    assert [unit for path, unit in units if path.startswith(".qemu.")] == \
        ["instructions/µs (QEMU)"]
    assert summary["bootloader_peak"] == {"rollback": {"value": 1376, "unit": "bytes"},
                                          "trial": {"value": 1212, "unit": "bytes"}}
    assert data["bootloader"]["cases"]["rollback"]["margin_bytes"] == 8192 - 1376 - 64


def test_the_bootloader_s_cases_and_the_main_stack_are_given_per_workload():
    workloads = {"W1": {"runs": [node_run(1, peaks(300), peaks(300), msp=(832, 224)),
                                 node_run(2, peaks(300), peaks(300), msp=(832, 240))]},
                 "W3": {"runs": [node_run(1, peaks(300), peaks(300), msp=(832, 300))]}}
    rest = _rest(workloads)
    trial = rest["bootloader"]["cases"]["trial"]
    # Two trial starts in each W3_CONSOLE, which _rest() gives every run.
    assert trial["workloads"] == ["W1"] * 4 + ["W3"] * 2
    assert trial["by_workload"] == {"W1": {"max": 1212, "min": 1212, "spread": 0},
                                    "W3": {"max": 1212, "min": 1212, "spread": 0}}
    handler = rest["msp"]["handler_peak_bytes"]
    assert handler["max"] == 300
    assert handler["by_workload"] == {"W1": {"max": 240, "min": 224, "spread": 16},
                                      "W3": {"max": 300, "min": 300, "spread": 0}}
    assert rest["counters"]["can"]["done"]["by_workload"]["W1"] == {"max": 102, "min": 101,
                                                                   "spread": 1}


# ---------------------------------------------------------------------------- the payloads


CM3_LOOP = (paths.cm3_payload("loop", "a", ".elf"), paths.cm3_payload("loop", "a"))


@pytest.mark.skipif(not all(path.exists() for path in CM3_LOOP),
                    reason="no cm3 build (scripts/test-target.sh --build-only makes one)")
def test_a_raw_payload_must_be_its_elf_s_loaded_bytes(tmp_path):
    program, raw = CM3_LOOP
    assert bench.loaded_bytes(elf.read(program)) == raw.read_bytes()
    stale = tmp_path / "payload_loop_a.bin"
    data = bytearray(raw.read_bytes())
    data[-1] ^= 0xFF
    stale.write_bytes(bytes(data))
    good = bench.Programs({"payload_loop_a": program}, {"payload_loop_a": raw}, "test")
    bench.check_payloads(good)
    bad = bench.Programs({"payload_loop_a": program}, {"payload_loop_a": stale}, "test")
    with pytest.raises(results.BuildIdMismatch, match="is not the loaded bytes"):
        bench.check_payloads(bad)
    # A payload packed without its ELF among the checked binaries is not tied to the tree.
    unchecked = bench.Programs({}, {"payload_loop_a": raw}, "test")
    with pytest.raises(results.BuildIdMismatch, match="has no ELF among the checked binaries"):
        bench.check_payloads(unchecked)


# ------------------------------------------------------------------- lib/boot's objects, tied


def ar_archive(members: dict[str, bytes]) -> bytes:
    """A GNU ar archive of `members` as CMake's ar writes one: a symbol table ("/"), a table of
    the names longer than 15 characters ("//", each name ending "/\\n"), then the members, each
    on an even byte."""
    def header(name: str, size: int) -> bytes:
        return (f"{name:<16}{0:<12}{0:<6}{0:<6}{644:<8}{size:<10}".encode() + b"`\n")

    def padded(body: bytes) -> bytes:
        return body + b"\n" * (len(body) & 1)

    longs = b""
    names = {}
    for name in members:
        if len(name) > 15:
            names[name] = f"/{len(longs)}"
            longs += name.encode() + b"/\n"
        else:
            names[name] = f"{name}/"
    out = b"!<arch>\n" + header("/", 5) + padded(b"\0\0\0\0\0")
    out += header("//", len(longs)) + padded(longs)
    for name, body in members.items():
        out += header(names[name], len(body)) + padded(body)
    return out


BOOT_OBJECTS = {"boot.c.obj": b"\x7fELF boot", "boot_writer.c.obj": b"\x7fELF the writer"}


def boot_build(tmp_path, objects: dict[str, bytes] | None = None):
    """A cm3 build directory with lib/boot's archive of BOOT_OBJECTS, its object files
    (`objects`, by default the same bytes), a bootloader and a node ELF that are newer, and their
    link maps, which link from the archive. (maps, elfs, build directory)."""
    build = tmp_path / "cm3"
    archive = build / "lib" / "boot" / "libfcn_boot.a"
    directory = archive.parent / "CMakeFiles" / "fcn_boot.dir"
    directory.mkdir(parents=True)
    archive.write_bytes(ar_archive(BOOT_OBJECTS))
    for name, body in (objects or BOOT_OBJECTS).items():
        (directory / name).write_bytes(body)
    maps, elfs = {}, {}
    for name, members in (("fcn_boot_cm3", BOOT_OBJECTS), ("fcn_node_cm3_a", ["boot.c.obj"])):
        elfs[name] = build / f"{name}.elf"
        elfs[name].write_bytes(b"\x7fELF")
        maps[name] = build / f"{name}.map"
        maps[name].write_text(
            "Discarded input sections\n\n .text.x 0x0 0x4 lib/other/libfcn_boot.a(x.c.obj)\n\n"
            "Linker script and memory map\n\n"
            + "".join(f" .text.f        0x00001000       0x10 lib/boot/libfcn_boot.a({member})\n"
                      for member in members))
    past = archive.stat().st_mtime_ns - 10**9
    os.utime(archive, ns=(past, past))
    return maps, elfs, build


def test_the_members_of_an_ar_archive_are_read_with_their_long_names(tmp_path):
    path = tmp_path / "lib.a"
    path.write_bytes(ar_archive({**BOOT_OBJECTS, "odd.c.obj": b"x"}))
    assert bench.archive_members(path) == {**BOOT_OBJECTS, "odd.c.obj": b"x"}
    path.write_bytes(b"!<thin>\n")
    with pytest.raises(ValueError, match="no ar archive"):
        bench.archive_members(path)


def test_lib_boot_s_object_files_are_tied_to_the_archive_the_maps_name(tmp_path):
    maps, elfs, build = boot_build(tmp_path)
    archive, objects = bench.tie_objects(maps, elfs, build)
    # The archive of the memory map, not the one among the discarded input sections.
    assert archive == build / "lib" / "boot" / "libfcn_boot.a"
    directory = archive.parent / "CMakeFiles" / "fcn_boot.dir"
    assert objects == {name: directory / name for name in BOOT_OBJECTS}
    assert bench.linked_archive(maps)[1] == {"fcn_boot_cm3": set(BOOT_OBJECTS),
                                            "fcn_node_cm3_a": {"boot.c.obj"}}


def test_an_object_file_that_is_not_its_archive_member_is_refused(tmp_path):
    """An object compiled after the archive was made (or of another build): its sizes would not
    be those of the objects the maps count. The bench's stale-build status (BuildIdMismatch)."""
    maps, elfs, build = boot_build(tmp_path, {**BOOT_OBJECTS, "boot_writer.c.obj": b"\x7fELF new"})
    with pytest.raises(results.BuildIdMismatch,
                       match=r"boot_writer\.c\.obj is not the member boot_writer\.c\.obj of "):
        bench.tie_objects(maps, elfs, build)


def test_an_archive_newer_than_an_elf_linked_from_it_is_refused(tmp_path):
    maps, elfs, build = boot_build(tmp_path)
    archive = build / "lib" / "boot" / "libfcn_boot.a"
    late = elfs["fcn_node_cm3_a"].stat().st_mtime_ns + 10**9
    os.utime(archive, ns=(late, late))
    with pytest.raises(results.BuildIdMismatch,
                       match=r"is newer than fcn_boot_cm3 .*, fcn_node_cm3_a .*, linked from it"):
        bench.tie_objects(maps, elfs, build)


def test_an_object_file_missing_or_two_archives_of_one_name_are_refused(tmp_path):
    maps, elfs, build = boot_build(tmp_path, {"boot.c.obj": BOOT_OBJECTS["boot.c.obj"]})
    with pytest.raises(FileNotFoundError, match="boot_writer.c.obj of .*: 0 object files"):
        bench.tie_objects(maps, elfs, build)
    maps["fcn_node_cm3_a"].write_text(maps["fcn_node_cm3_a"].read_text().replace(
        "lib/boot/libfcn_boot.a", "elsewhere/libfcn_boot.a"))
    with pytest.raises(bench.Refused, match="one archive expected"):
        bench.tie_objects(maps, elfs, build)


def _programs_files(root, missing=None) -> None:
    """Every file prepare_programs() takes from a build root `root`, empty, but `missing`."""
    files = [root / "cm3" / "platform" / "cm3" / "fcn_boot_cm3.elf",
             root / "cm3" / "platform" / "cm3" / "fcn_boot_cm3.map",
             root / "release" / "bin" / "fcn_flash"]
    files += [root / "cm3" / "node" / f"fcn_node_cm3_{slot}{suffix}"
              for slot in "ab" for suffix in (".elf", ".bin", ".map")]
    files += [root / "cm3" / "payloads" / f"payload_{kind}{suffix}"
              for kind in ("loop_a", "fault_b") for suffix in (".elf", ".bin")]
    for path in files:
        if path != missing:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")


@pytest.mark.parametrize("missing", ["fcn_boot_cm3.map", "fcn_node_cm3_b.map"])
def test_a_missing_link_map_refuses_the_bench_before_anything_is_measured(tmp_path, monkeypatch,
                                                                          missing):
    """prepare_programs() refuses it (FileNotFoundError: no result, exit status 1, as for a
    missing ELF), and so does sizes_of() for Programs made without it: never a result whose
    sizes lack a program's libraries."""
    monkeypatch.setenv("FCN_BUILD_ROOT", str(tmp_path))
    monkeypatch.delenv("FCN_BOOT_CM3", raising=False)
    monkeypatch.delenv("FCN_FLASH_TOOL", raising=False)
    _programs_files(tmp_path)
    programs = bench.prepare_programs(build=False)
    assert set(programs.maps) == set(bench.PROGRAMS_WITH_MAPS)
    path = next(path for path in programs.maps.values() if path.name == missing)
    path.unlink()
    with pytest.raises(FileNotFoundError, match=f"{re.escape(str(path))} not found"):
        bench.prepare_programs(build=False)
    with pytest.raises(FileNotFoundError, match=f"the link map of .*{missing}.* not found"):
        bench.sizes_of(programs)


CM3_BOOT_LIBRARY = paths.build_root() / "cm3" / "lib" / "boot" / "libfcn_boot.a"


@pytest.mark.skipif(not CM3_BOOT_LIBRARY.exists() or not paths.cm3_boot_binary().exists()
                    or shutil.which("arm-none-eabi-size") is None,
                    reason="no cm3 build or no arm-none-eabi-size (scripts/test-target.sh "
                           "--build-only makes the build)")
def test_the_real_objects_of_lib_boot_compiled_and_linked():
    """The cm3 build's lib/boot: its object files are its archive's members, compiled with no
    data; the bootloader links boot.c.obj only (it writes no slot), the node both; what a program
    links of an object is no more than was compiled of it."""
    programs = {"fcn_boot_cm3": paths.cm3_boot_binary(),
                "fcn_node_cm3_a": paths.cm3_node("a", ".elf")}
    maps = {name: path.with_suffix(".map") for name, path in programs.items()}
    archive, objects = bench.tie_objects(maps, programs, paths.build_root() / "cm3")
    assert archive == CM3_BOOT_LIBRARY and set(objects) == {"boot.c.obj", "boot_writer.c.obj"}
    compiled = bench.compiled_sizes(objects)
    assert all(entry["text"] > 0 and entry["data"] == entry["bss"] == 0
               for entry in compiled.values())
    for name, members in (("fcn_boot_cm3", {"boot.c.obj"}), ("fcn_node_cm3_a", set(objects))):
        linked = bench.library_sizes(maps[name])["objects"]["libfcn_boot.a"]
        assert set(linked) == members, name
        for member, entry in linked.items():
            assert 0 < entry["text"] + entry["rodata"] <= compiled[member]["text"], (name, member)
