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
a missing link map refuses the bench before anything is measured. The controller model's static
chain is the deepest sum of static frames from each handler through both call graphs (recursion
refused), counted on the cm3 build's own objects compiled again into a scratch directory (the
build untouched; an object whose code is not its command's refused). A heap that heap_4 never set
up has no minimum ever free in the result, and the result's note does not begin with the POSIX
port's sentence. W4, the update over the bus: a run whose flasher did not commit the whole image
(every block planned and answered) with its check step ok, or whose trial did not read as 2.0.0
and end CONFIRMED in slot B, writes no result (exit status 1); W4's records drop the marks of
what did not run and say what they covered (the routine's confirm only where it ran); what the
result keeps of the flasher's report has no time; W4/B's mirror is the stream from node B's
start, and its boot record is the power-on's second start; the task stats of a growing stream
are read as from the whole file. With fakes for QEMU, the bridge, the flasher and the tester's
UDS: a flasher step or a W4/B step that failed by the error of a stall while the guest's bytes
paused and resumed in it or the step before it is HostStalled, any other failure a plain
refusal, each with the run's console; the pauses W4 makes itself (the stop of node A, the
node's restart at the ECUReset) make no stall; and Bench.w4() repeats once a run that a stall
or a WATCHDOG start broke, a second such run refusing W4."""
from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import re
import shutil
import sys
import time
from types import SimpleNamespace

import can
import pytest

from fcn_tools import canmirror, cm3node, elf, paths, results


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


def w4_facts(result: str = "committed", size: int = 66_000, blocks: int = 65,
             answered: int | None = None, check: bool = True, version: str = "2.0.0",
             confirm_state: str = "CONFIRMED", slot: str = "B",
             delivered: tuple = (9527, 40), synced: tuple = (9527, 40)) -> dict:
    """One W4 run's facts (the result's w4.runs) as Bench.w4() keeps them; `answered` blocks
    answered, `blocks` by default; W4/A's and W4/B's rx_delivered and frames_in_synced."""
    steps = {"boot_info": True, "linked_slot": True, "transfer": True, "check": check}
    return {"run": 1,
            "flasher": {"result": result, "failed_step": None if check else "check",
                        "steps_ok": steps, "nrcs": {} if check else {"check": 0x72},
                        "bytes": size, "blocks": blocks,
                        "blocks_answered": blocks if answered is None else answered,
                        "block_data": 1024, "chosen_image": {"slot": "B", "linked_slot": "B"}},
            "trial": {"version_read": version,
                      "boot_info_after": {"slot": slot, "confirm_state": confirm_state}},
            "reception": {start: {"rx_delivered": d, "frames_in_synced": f}
                          for start, d, f in zip(("W4/A", "W4/B"), delivered, synced)},
            "bridge": {"starts": 2}}


def w5_facts(bus_off_periods: int = 1, state: str = "CONFIRMED", reply: dict | None = None,
             error: str | None = None, start: int = 1) -> dict:
    """One W5 run's facts (the result's w5.runs) as Bench.w5() keeps them: the armed injection
    at `start` with the guest's `reply` (tx_errors=32 unless `error`), the monitor and the
    controller's state."""
    answered = {"tx_errors": "32"} if reply is None and error is None else reply
    return {"run": 1,
            "injection": [{"start": start, "command": "can.inject tx 32", "reply": answered,
                           "error": error}],
            "monitor": {"state": state, "periods_needed": 50, "bus_off_periods": bus_off_periods,
                        "unacked_periods": 2, "not_active_periods": 2, "requested_period": 53,
                        "window_restarts": 0},
            "can": {"bus_off": 1, "state": "active", "tec": 0, "rec": 0, "tx_failed": 32,
                    "bus_off_events": 1},
            "bridge": {"starts": 1}}


def _data(workloads: dict, w4: list[dict] | None = None, w5: list[dict] | None = None) -> dict:
    """A result's data as measure() puts it together, from `workloads` and W4's and W5's facts
    (one run of each that exercised its paths, by default)."""
    data = {**_rest(workloads), "stacks": bench.stacks_of(workloads),
            "w4": {"runs": [w4_facts()] if w4 is None else w4},
            "w5": {"runs": [w5_facts()] if w5 is None else w5}}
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


def _ci(file: str, functions: dict[str, tuple[int, str]], calls: list[tuple[str, str]]) -> str:
    """A call graph as GCC's -fcallgraph-info=su writes it for `file`: each function (title ->
    its stack and its kind) a node, each call an edge, a callee it does not define an ellipse."""
    lines = [f'graph: {{ title: "{file}"']
    for title, (stack, kind) in functions.items():
        name = title.rsplit(":", 1)[-1]
        lines.append(f'node: {{ title: "{title}" label: "{name}\\n{file}:1:1\\n{stack} bytes '
                     f'({kind})" }}')
    for source, target in calls:
        if target not in functions:
            lines.append(f'node: {{ title: "{target}" label: "{target}\\n<built-in>" shape : '
                         'ellipse }')
        lines.append(f'edge: {{ sourcename: "{source}" targetname: "{target}" '
                     f'label: "{file}:2:3" }}')
    return "\n".join([*lines, "}"])


DRIVER_CI = _ci("/s/cm3_can.c",
                {"IRQ31_Handler": (8, "static"), "UART1_RX_Handler": (120, "static"),
                 "/s/cm3_can.c:pass": (64, "static")},
                # The deepest callee is not always the first nor the last one called with a frame
                # (wire_rx's is smaller than pass's path), so the chain is the max over all.
                [("IRQ31_Handler", "/s/cm3_can.c:pass"), ("IRQ31_Handler", "can_ctrl_wire_rx"),
                 ("UART1_RX_Handler", "can_ctrl_wire_rx"),
                 ("UART1_RX_Handler", "/s/cm3_can.c:pass"), ("UART1_RX_Handler", "cm3_link_push"),
                 ("/s/cm3_can.c:pass", "can_ctrl_tx_submit"),
                 ("/s/cm3_can.c:pass", "__indirect_call")])
MODEL_CI = _ci("/s/can_ctrl.c",
               {"can_ctrl_tx_submit": (24, "static"), "can_ctrl_wire_rx": (16, "static"),
                "/s/can_ctrl.c:catch_up": (128, "dynamic,bounded")},
               [("can_ctrl_tx_submit", "/s/can_ctrl.c:catch_up"),
                ("/s/can_ctrl.c:catch_up", "memset")])


def test_the_model_s_static_chain_is_the_deepest_path_from_each_handler():
    """Per handler, the deepest sum of frames through both files' functions (a call into the
    other file by its external name); calls out of them listed, never counted; a frame that is
    not static named; recursion, or no handler, refused."""
    chains = bench.static_chains([DRIVER_CI, MODEL_CI])
    assert chains["by_entry"] == {
        # Each handler through pass (64 + 24 + 128), not wire_rx (16): pass is IRQ31's first
        # callee with a frame and UART1_RX's last.
        "IRQ31_Handler": {"bytes": 8 + 64 + 24 + 128,
                          "chain": ["IRQ31_Handler", "pass", "can_ctrl_tx_submit", "catch_up"]},
        "UART1_RX_Handler": {"bytes": 120 + 64 + 24 + 128,
                             "chain": ["UART1_RX_Handler", "pass", "can_ctrl_tx_submit",
                                       "catch_up"]}}
    assert (chains["max"], chains["entry"]) == (336, "UART1_RX_Handler")
    assert chains["calls_outside"] == ["cm3_link_push", "indirect call", "memset"]
    assert chains["not_static"] == ["catch_up"]
    # Without the model's graph, its functions are calls out of the driver's.
    alone = bench.static_chains([DRIVER_CI])
    assert alone["max"] == 120 + 64 and "can_ctrl_tx_submit" in alone["calls_outside"]
    looped = _ci("/s/x.c", {"A_Handler": (8, "static"), "/s/x.c:f": (8, "static")},
                 [("A_Handler", "/s/x.c:f"), ("/s/x.c:f", "A_Handler")])
    with pytest.raises(ValueError, match="recursion: A_Handler -> f -> A_Handler"):
        bench.static_chains([looped])
    with pytest.raises(ValueError, match="no \\*_Handler"):
        bench.static_chains([MODEL_CI])
    workloads = {"W1": {"runs": [node_run(1, peaks(300), peaks(300), msp=(832, 552))]}}
    assert "model_static_chain_bytes" not in bench.msp_of(workloads)
    assert bench.msp_of(workloads, chains)["model_static_chain_bytes"] == chains


CM3_MODEL_OBJECTS = [paths.build_root() / "cm3" / relative for relative in bench.MODEL_OBJECTS]


@pytest.mark.skipif(not all(path.exists() for path in CM3_MODEL_OBJECTS)
                    or shutil.which("arm-none-eabi-gcc") is None,
                    reason="no cm3 build or no arm-none-eabi-gcc (scripts/test-target.sh "
                           "--build-only makes the build)")
def test_the_real_model_chain_is_counted_on_the_build_s_own_code(tmp_path):
    """The cm3 build's driver and model compiled again by its own commands into a scratch
    directory, the build untouched: each handler that runs the model reaches can_ctrl's code
    through the pass, the driver's ISR is an indirect call out of the chain, every frame is
    static. A build object whose code is not its command's refuses the count."""
    build_dir = paths.build_root() / "cm3"
    before = {path: path.stat().st_mtime_ns for path in CM3_MODEL_OBJECTS}
    chains = bench.model_chain_of(build_dir, tmp_path / "su")
    assert {path: path.stat().st_mtime_ns for path in CM3_MODEL_OBJECTS} == before
    assert not any(path.with_suffix(suffix).exists() for path in CM3_MODEL_OBJECTS
                   for suffix in (".su", ".ci"))
    assert {"IRQ31_Handler", "TIMER1_Handler", "UART1_RX_Handler"} <= set(chains["by_entry"])
    for name in ("IRQ31_Handler", "TIMER1_Handler", "UART1_RX_Handler"):
        found = chains["by_entry"][name]
        assert found["chain"][:2] == [name, "pass"], found
        assert any(function.startswith("can_ctrl_") for function in found["chain"]), found
    assert chains["max"] == max(found["bytes"] for found in chains["by_entry"].values()) > 0
    assert "indirect call" in chains["calls_outside"] and chains["not_static"] == []
    assert chains["objects"] == list(bench.MODEL_OBJECTS)
    # The build's cm3_can object with one byte of its code changed: not the command's code.
    stale = tmp_path / "stale"
    stale.mkdir()
    shutil.copy2(build_dir / "compile_commands.json", stale / "compile_commands.json")
    for path, relative in zip(CM3_MODEL_OBJECTS, bench.MODEL_OBJECTS, strict=True):
        (stale / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, stale / relative)
    image = bench.elf.read(stale / bench.MODEL_OBJECTS[0])
    code = next(section for section in image.sections
                if section.flags & bench.SHF_EXECINSTR and section.size)
    data = bytearray((stale / bench.MODEL_OBJECTS[0]).read_bytes())
    data[code.offset] ^= 0xFF
    (stale / bench.MODEL_OBJECTS[0]).write_bytes(bytes(data))
    with pytest.raises(bench.results.BuildIdMismatch, match="cm3_can.c.obj is not the code"):
        bench.model_chain_of(stale, tmp_path / "su2")


# ---------------------------------------------------------------------------------------- W4


@pytest.mark.parametrize("facts, why", [
    (w4_facts(result="failed"), "the flasher's result is failed, not committed"),
    (w4_facts(result="trial"), "the flasher's result is trial, not committed"),
    # 66,000 bytes are 65 blocks of 1,024 (64 whole and one of 464): 64 left one out.
    (w4_facts(blocks=64), "64 blocks for an image of 66000 bytes, not one per 1024 bytes"),
    (w4_facts(size=None), "65 blocks for an image of None bytes"),
    # The whole image planned, one block less answered.
    (w4_facts(answered=64), "64 of 65 blocks answered"),
    (w4_facts(check=False), "the check step is not ok"),
    (w4_facts(version="1.0.0"), "the trial read as version 1.0.0, not 2.0.0"),
    (w4_facts(confirm_state="WAITING"), "the trial ended WAITING, not CONFIRMED"),
    (w4_facts(slot="A"), "the trial ended in slot A, not B"),
    # A frame the bridge took from the bus that the guest never put into its receive FIFO, in
    # either start; more delivered than counted is fine (frames of the start before W4/B's
    # SYNC, or a count read while one was on its way).
    (w4_facts(delivered=(9526, 40)),
     "W4/A: the guest delivered 9526 frames of the 9527 the bridge took from the bus"),
    (w4_facts(delivered=(9530, 39)),
     "W4/B: the guest delivered 39 frames of the 40 the bridge took from the bus"),
    (w4_facts(delivered=(None, 40)),
     "W4/A: the guest delivered None frames of the 9527 the bridge took from the bus"),
])
def test_a_w4_that_did_not_exercise_its_paths_is_refused(facts, why):
    assert bench.w4_not_exercised(w4_facts()["flasher"], w4_facts()["trial"],
                                  w4_facts()["reception"]) == []
    found = bench.w4_not_exercised(facts["flasher"], facts["trial"], facts["reception"])
    assert len(found) == 1 and found[0].startswith(why), found
    with pytest.raises(bench.Refused, match=re.escape(
            f"W4/W5 did not exercise the paths it reports: W4 run 1: {why}")):
        bench.check_exercised({"w4": {"runs": [facts]}, "w5": {"runs": [w5_facts()]}})
    # Before the reset there is no trial yet: only the flasher's part is checked.
    assert bench.w4_not_exercised(facts["flasher"], None) == \
        ([] if why.startswith(("the trial", "W4/")) else found)


def test_a_w4_run_without_its_receive_counts_is_refused():
    facts = w4_facts()
    del facts["reception"]["W4/B"]
    with pytest.raises(bench.Refused, match=re.escape(
            "W4 run 1: W4/B: the guest delivered None frames of the None the bridge took")):
        bench.check_exercised({"w4": {"runs": [facts]}, "w5": {"runs": [w5_facts()]}})


@pytest.mark.parametrize("facts, why", [
    # The rule of the bus-off: no period of the trial saw it (a SIM path that did nothing, or a
    # driver whose status never leaves error active, gives 0).
    (w5_facts(bus_off_periods=0), "bus_off_periods 0, not >= 1: no period of the trial saw"),
    (w5_facts(bus_off_periods=None), "bus_off_periods None, not >= 1"),
    (w5_facts(state="WAITING"), "the trial ended WAITING, not CONFIRMED"),
    # The injection refused by the guest, answered otherwise, or sent at a later start.
    (w5_facts(error="the node refused it"), "the armed 'can.inject tx 32' was not carried out"),
    (w5_facts(reply={"tx_errors": "5"}), "the armed 'can.inject tx 32' was not carried out"),
    (w5_facts(start=2), "the armed 'can.inject tx 32' was not carried out"),
])
def test_a_w5_that_did_not_exercise_its_paths_is_refused(facts, why):
    assert bench.w5_not_exercised(w5_facts()) == []
    found = bench.w5_not_exercised(facts)
    assert len(found) == 1 and found[0].startswith(why), found
    with pytest.raises(bench.Refused, match=re.escape(
            f"W4/W5 did not exercise the paths it reports: W5 run 1: {why}")):
        bench.check_exercised({"w4": {"runs": [w4_facts()]}, "w5": {"runs": [facts]}})
    # No injection at all is refused as well.
    assert bench.w5_not_exercised({**w5_facts(), "injection": []})[0].startswith(
        "the armed 'can.inject tx 32' was not carried out")


def test_a_result_without_w4_or_w5_or_whose_runs_did_not_exercise_them_is_not_written(
        monkeypatch, tmp_path, capsys):
    """The synthetic failures of the rule: a result in which W4 failed, one in which W5's trial
    saw no bus-off, and one without W4 or W5, each written nowhere with exit status 1."""
    workloads = {"W1": {"runs": [node_run(1, peaks(300), peaks(300))]}}
    failed = _data(workloads, [w4_facts(result="failed"), {**w4_facts(), "run": 2}])
    assert _main_with(monkeypatch, tmp_path / "failed", failed) == 1
    assert "no result written: W4/W5 did not exercise the paths it reports: W4 run 1: the " \
        "flasher's result is failed, not committed" in capsys.readouterr().err
    assert not (tmp_path / "failed" / "target.json").exists()
    no_bus_off = _data(workloads, w5=[w5_facts(), {**w5_facts(bus_off_periods=0), "run": 2}])
    assert _main_with(monkeypatch, tmp_path / "no_bus_off", no_bus_off) == 1
    assert "no result written: W4/W5 did not exercise the paths it reports: W5 run 2: " \
        "bus_off_periods 0, not >= 1" in capsys.readouterr().err
    assert not (tmp_path / "no_bus_off" / "target.json").exists()
    assert _main_with(monkeypatch, tmp_path / "none", _data(workloads, [], [])) == 1
    assert "W4/W5 did not exercise the paths it reports: no W4 run; no W5 run" in \
        capsys.readouterr().err
    assert not (tmp_path / "none" / "target.json").exists()
    assert _main_with(monkeypatch, tmp_path / "fine", _data(workloads)) == 0
    written = json.loads((tmp_path / "fine" / "target.json").read_text())
    assert written["w5"]["runs"][0]["monitor"]["bus_off_periods"] == 1
    assert "W5 run 1: bus_off_periods 1, unacked_periods 2, window_restarts 0" in \
        capsys.readouterr().out


def test_w4_s_records_drop_the_marks_and_say_what_they_covered():
    workloads = {"W1": {"runs": [node_run(1, peaks(300), peaks(300), msp=(832, 224))]},
                 "W4/A": {"runs": [node_run(1, peaks(300, flash=1300), peaks(300, flash=1364),
                                            msp=(832, 304))]},
                 "W4/B": {"runs": [{**node_run(1, peaks(310), peaks(320), msp=(832, 280)),
                                    "confirmed_by": "routine"}]}}
    stacks = bench.stacks_of(workloads)
    assert [task for task, entry in stacks.items() if "not_exercised" in entry] == []
    assert all(entry["covered_by"] == bench.W4_COVERED_BY for entry in stacks.values())
    # W5's record adds its bus-off and recovery to what every task's peaks covered.
    with_w5 = bench.stacks_of({**workloads, "W5": {"runs": [node_run(1, peaks(300),
                                                                     peaks(310))]}})
    assert all(entry["covered_by"] == {**bench.W4_COVERED_BY,
                                       "W5": "bus-off and recovery in a trial (image B)"}
               for entry in with_w5.values())
    assert [task for task, entry in with_w5.items() if "not_exercised" in entry] == []
    assert stacks["flash"]["peak_b_bytes"]["by_workload"]["W4/A"]["max"] == 1364
    assert stacks["flash"]["margin_bytes"] == 2044 - 1364 - 64
    # W4/A alone (a run cut short) covers only what it ran, and the marks stand.
    half = bench.stacks_of({key: workloads[key] for key in ("W1", "W4/A")})
    assert half["flash"]["covered_by"] == {"W4/A": bench.W4_COVERED_BY["W4/A"]}
    assert {task for task, entry in half.items() if "not_exercised" in entry} == \
        {"can_rx", "diag", "flash"}
    # W4/A and W5 without W4/B are as many records as W4's two, but W5's bus-off does not run
    # W4/B's paths: the marks stand.
    half_w5 = bench.stacks_of({**{key: workloads[key] for key in ("W1", "W4/A")},
                               "W5": {"runs": [node_run(1, peaks(300), peaks(310))]}})
    assert {task for task, entry in half_w5.items() if "not_exercised" in entry} == \
        {"can_rx", "diag", "flash"}
    msp = bench.msp_of(workloads)
    assert msp["by_workload"] == {"W1": 224, "W4/A": 304, "W4/B": 280}
    assert msp["handler_peak_bytes"]["max"] == 304
    assert msp["pre_m8_handler_peak"]["bytes"] == 224
    # A W4/B run whose trial confirmed itself first (the routine answered 7F 31 22): W4/B's
    # covered_by no longer names the routine's confirm.
    workloads["W4/B"]["runs"].append({**node_run(2, peaks(310), peaks(320)),
                                      "confirmed_by": "node"})
    assert {entry["covered_by"]["W4/B"] for entry in bench.stacks_of(workloads).values()} == {
        "ECUReset, trial start, UDS reads, the trial's own confirm (image B; the routine "
        "answered 7F 31 22 in run(s) 2)"}


def test_what_w4_keeps_of_the_flasher_s_report_has_no_time():
    report = {"result": "committed", "failed_step": None, "slot": "B", "linked_slot": "B",
              "blocks": 65, "block_data": 1024, "blocks_s": [0.1] * 65, "total_s": 12.5,
              "image": {"path": "/w/node_b_2.0.0.img", "size": 66_000, "version": "2.0.0",
                        "sha256": "ab" * 32},
              "transfer": {"bytes": 66_000, "duration_s": 9.1, "bytes_per_s": 7252.7},
              "steps": [{"name": "boot_info", "ok": True, "start_s": 0.0, "duration_s": 0.2},
                        {"name": "check", "ok": False, "nrc": 0x72, "start_s": 9.5,
                         "duration_s": 0.4, "error": "NRC"}]}
    facts = bench.flasher_facts(report)
    assert facts == {"result": "committed", "failed_step": None,
                     "steps_ok": {"boot_info": True, "check": False}, "nrcs": {"check": 0x72},
                     "bytes": 66_000, "blocks": 65, "blocks_answered": 65, "block_data": 1024,
                     "chosen_image": {"slot": "B", "linked_slot": "B",
                                      "file": "node_b_2.0.0.img", "version": "2.0.0",
                                      "sha256": "ab" * 32}}
    # The report's times (the tester's clock, QEMU un-icounted) are left behind.
    assert not {"start_s", "duration_s", "blocks_s", "total_s", "transfer"} & \
        set(re.findall(r'"(\w+)":', json.dumps(facts)))


def test_a_w4_run_its_flasher_failed_by_a_stall_is_repeated_once(tmp_path):
    two_starts = W3_CONSOLE.replace("IMAGE_FAULT", "REQUESTED")
    causes = [start.cause for start in bench.parse_starts(two_starts)]
    bench_runs = bench.Bench(bench.Programs({}, {}, "test"), tmp_path)
    calls = []

    def stalls(times: int):
        def run(directory):
            calls.append(directory)
            if len(calls) <= times:
                raise bench.HostStalled("step transfer failed while the guest's bytes paused",
                                        [two_starts])
            return [two_starts], "measured"
        return run

    assert bench_runs.attempt("W4 run 1", tmp_path / "W4", causes, stalls(1)) == \
        ([two_starts], "measured")
    assert calls == [tmp_path / "W4", tmp_path / "W4" / "repeat"]
    assert bench_runs.repeated == [{"run": "W4 run 1", "starts": causes,
                                    "files": str(tmp_path / "W4")}]
    calls.clear()
    with pytest.raises(bench.Refused, match="W4 run 2: step transfer failed"):
        bench_runs.attempt("W4 run 2", tmp_path / "W4b", causes, stalls(2))
    # Any other refusal, with the starts it expected, is not repeated.
    calls.clear()

    def refused(directory):
        calls.append(directory)
        raise bench.Refused("W4 did not exercise the paths it reports", [two_starts])

    with pytest.raises(bench.Refused, match="W4 run 3: W4 did not exercise"):
        bench_runs.attempt("W4 run 3", tmp_path / "W4c", causes, refused)
    assert len(calls) == 1


def test_w4_b_s_mirror_is_the_stream_from_node_b_s_start(tmp_path):
    """A start is the first ONLINE of a nonce other than the one before it (the bridge's rule):
    the nonces 7, 7, 9, 7 are three starts. W4/B's mirror is the stream from the second."""
    def frames(count: int) -> bytes:
        return b"".join(canmirror.encode_frame(can.Message(arbitration_id=0x7F0 + n,
                                                           data=bytes([n]), is_extended_id=False))
                        for n in range(count))

    first = canmirror.encode_online(7) + frames(3) + canmirror.encode_online(7) + frames(1)
    second = canmirror.encode_online(9) + frames(2)
    third = canmirror.encode_online(7)
    data = first + second + third
    assert bench.start_offsets(data) == [0, len(first), len(first) + len(second)]
    (tmp_path / "uart1.bin").write_bytes(data)
    assert bench.mirror_of(tmp_path)["unknown_frames"] == 6
    from_b = bench.mirror_of(tmp_path, start=2)
    assert (from_b["unknown_frames"], from_b["bad_blocks"]) == (2, 0)
    with pytest.raises(bench.Refused, match="3 starts of the node, no start 4"):
        bench.mirror_of(tmp_path, start=4)


@pytest.mark.parametrize("names", [("W1", "W2", "W3"), ("W1", "W2", "W3", "W4/A", "W4/B", "W5")])
def test_the_plot_s_footnote_names_the_workloads_of_its_result(monkeypatch, tmp_path, names):
    """The plot of a result built here (not the committed one, which a later run replaces)
    names in its footnote the workloads of that result, each once and no other; a task's tick
    says "(no bus)" only in a result without W4's records."""
    pyplot = pytest.importorskip("matplotlib.pyplot")
    workloads = {name: {"runs": [node_run(1, peaks(300), peaks(300))]} for name in names}
    result = {**_data(workloads), "config": {"runs": 1}}
    notes, figures = [], []
    monkeypatch.setattr(bench.plotstyle, "footnote", lambda fig, text: notes.append(text))
    monkeypatch.setattr(bench.plotstyle, "save", lambda fig, path: figures.append(fig))
    bench.plot(result, tmp_path / "target.png")
    (note,) = notes
    named = re.search(r" 1 run\(s\) of (.*?); ", note)
    assert named and named.group(1).split(", ") == list(names), note
    (fig,) = figures
    ticks = [label.get_text() for label in fig.axes[0].get_xticklabels()]
    pyplot.close(fig)
    marked = {tick.split("\n")[0] for tick in ticks if tick.endswith("\n(no bus)")}
    assert marked == (set() if "W4/A" in names else {"can_rx", "diag", "flash"}), ticks


def test_the_task_stats_of_a_growing_stream_are_read_as_from_the_whole_file(tmp_path):
    """TaskStatsReader decodes only what the file gained since its last call: cut anywhere, a
    packet cut in two included, it gives what a reader of the file so far gives."""
    names = list(cm3node.TASK_STACKS)

    def task_stats(index: int) -> bytes:
        return canmirror.encode_frame(can.Message(arbitration_id=0x600,
                                                  data=bytes([index]) + bytes(7),
                                                  is_extended_id=False))

    other = canmirror.encode_frame(can.Message(arbitration_id=0x610, data=bytes(8),
                                               is_extended_id=False))
    data = canmirror.encode_online(7) + b"".join(
        task_stats(n % len(names)) + other for n in range(2 * len(names) + 1))
    path = tmp_path / "uart1.bin"
    path.write_bytes(b"")
    reader = bench.TaskStatsReader(path)
    for cut in (1, 9, 10, 23, len(data) // 2, len(data) - 3, len(data)):
        path.write_bytes(data[:cut])
        (tmp_path / "prefix.bin").write_bytes(data[:cut])
        assert reader.tasks() == bench.TaskStatsReader(tmp_path / "prefix.bin").tasks(), cut
    assert reader.tasks() == [names[n % len(names)] for n in range(2 * len(names) + 1)]


# ------------------------------------------------- W4's run, with fakes for QEMU, the bus and UDS

_START = "[0.000193] I boot: fcn_boot 0.1.0 starting: reset cause {}\n"
#: W4's power-on as its console shows it: node A's start, and the trial's after the ECUReset.
_W4_CONSOLE = _START.format("POWER_ON") + _START.format("REQUESTED")
#: A first attempt's console: node A's start, the watchdog's FATAL line, a start after it.
_W4_WATCHDOG = (_START.format("POWER_ON") + "[1.000000] FATAL watchdog: pc 0x21004ef8\n"
                + _START.format("WATCHDOG"))
#: How long a pause of the fake guest lasts: any pause it records counts as a stall's (the
#: fake's guest_silences() takes every one), and this only orders it among the bench's steps.
_PAUSE_S = 0.002


class _FakeBridge:
    """canbridge.Bridge's face that Bench.update_over_the_bus() uses, with the guest's pauses as
    a real bridge sees them: QEMU connected, node A synced at once. The guest writes while its
    CPU runs (one byte at each counters() call); the bench's stop of the CPU is a pause that
    ends with the guest's first byte after the cont, _PAUSE_S after it, and an ECUReset (the
    fake client's) is the node's restart, a pause that ends with node B's ONLINE, which the
    second SYNC answers. pause() is a stall of the host now. guest_silences() gives the pauses
    that overlap [start, end], as the bridge's does."""

    def __init__(self, spec: str, directory) -> None:
        self.connected = True
        self.uart1_path = directory / "uart1.bin"
        self.uart1_path.write_bytes(b"")
        self.pauses: list[tuple[float, float]] = []
        self.guest_bytes = 0
        self.running_from: float | None = 0.0  # None while the CPU is stopped
        self.stopped_at = 0.0
        self.synced_again_at: float | None = None  # the second SYNC, after an ECUReset
        self.frames_in_synced = 0  # the tester's requests; the guest delivers each

    def __enter__(self) -> "_FakeBridge":
        return self

    def __exit__(self, *exc) -> bool:
        return False

    def chardev_args(self) -> list[str]:
        return []

    def counters(self) -> dict:
        now = time.monotonic()
        if self.running_from is not None and now >= self.running_from:
            self.guest_bytes += 1
        restarted = self.synced_again_at is not None and now >= self.synced_again_at
        return {"syncs": 2 if restarted else 1, "starts": 2 if restarted else 1,
                "guest_bytes": self.guest_bytes, "link_bad": 0, "max_guest_silence_s": 0.5,
                "frames_in_synced": self.frames_in_synced}

    def guest_silences(self, start: float, end: float, longer_than: float) -> list:
        return [(begin, stop) for begin, stop in self.pauses if stop > start and begin < end]

    def stop(self) -> None:
        self.running_from, self.stopped_at = None, time.monotonic()

    def cont(self) -> None:
        self.running_from = time.monotonic() + _PAUSE_S
        self.pauses.append((self.stopped_at, self.running_from))

    def restart(self) -> None:
        self.synced_again_at = time.monotonic() + _PAUSE_S
        self.pauses.append((time.monotonic(), self.synced_again_at))

    def pause(self) -> None:
        begin = time.monotonic()
        time.sleep(_PAUSE_S)
        self.pauses.append((begin, time.monotonic()))


def _committed() -> dict:
    """A flasher's report of a download it committed, as the flasher writes it."""
    return {"result": "committed", "failed_step": None, "slot": "B", "linked_slot": "B",
            "blocks": 65, "block_data": 1024, "blocks_s": [0.1] * 65,
            "image": {"path": "/w/node_b_2.0.0.img", "size": 66_000, "version": "2.0.0"},
            "steps": [{"name": "transfer", "ok": True, "start_s": 0.1},
                      {"name": "check", "ok": True, "start_s": 9.0}]}


def _failed(error: str, nrc: int | None = None) -> dict:
    """A flasher's report whose transfer step failed with `error`."""
    failed = {"name": "transfer", "ok": False, "start_s": 0.1, "error": error}
    if nrc is not None:
        failed["nrc"] = nrc
    return {"result": "failed", "failed_step": "transfer", "steps": [
        {"name": "request_download", "ok": True, "start_s": 0.0}, failed]}


class _FakeClient:
    """W4/B's udsoncan client and the steps the bench takes with it (bench.Bench._reset_leg()'s
    names): a step in `pauses` has a stall of the host in it, and a step raises
    errors[step].pop(0) while that holds one (None for none). An ECUReset that does not fail
    restarts the node."""

    def __init__(self) -> None:
        self.errors: dict[str, list[Exception | None]] = {}
        self.pauses: set[str] = set()
        self.bridge: _FakeBridge | None = None

    def take(self, step: str) -> None:
        self.bridge.frames_in_synced += 1
        if step in self.pauses:
            self.bridge.pause()
        errors = self.errors.get(step) or [None]
        error = errors.pop(0)
        if error is not None:
            raise error

    def ecu_reset(self, kind: int) -> None:
        self.take("ecu_reset")
        self.bridge.restart()

    def change_session(self, session: int) -> None:
        self.take("extended_session")

    def start_routine(self, routine: int) -> None:
        self.take("confirm")


@pytest.fixture
def w4_fakes(monkeypatch, tmp_path):
    """A Bench whose W4 runs on fakes: the n-th board shows consoles[n], the flasher's runs give
    `flasher` in turn ((status, report), or an exception to raise), with a stall of the host in
    it when `flasher_pauses`, and W4/B's tester talks to `client`; the measurements are
    stand-ins. No QEMU, no bus."""
    fakes = SimpleNamespace(consoles=[], flasher=[], boards=[], bridges=[], client=_FakeClient(),
                            flasher_pauses=False)

    class Bridge(_FakeBridge):
        def __init__(self, spec: str, directory) -> None:
            super().__init__(spec, directory)
            fakes.bridges.append(self)
            fakes.client.bridge = self

    class FakeBoard:
        def __init__(self, *args, **kwargs) -> None:
            self.console = fakes.consoles[len(fakes.boards)]
            fakes.boards.append(self)

        def start(self) -> None:
            pass

        kill = start

        def stop(self) -> None:
            fakes.bridges[-1].stop()

        def cont(self) -> None:
            fakes.bridges[-1].cont()

        def running(self) -> bool:
            return True

        def wait_for(self, pattern: str, timeout: float):
            return SimpleNamespace(ended="matched")

        def uart0(self) -> str:
            return self.console

    def run_flasher(*args):
        status, report = fakes.flasher.pop(0)
        if fakes.flasher_pauses:
            fakes.bridges[-1].pause()
        if isinstance(report, Exception):
            raise report
        return status, report, None

    @contextlib.contextmanager
    def connect(spec: str, slow_link: bool = False):
        yield fakes.client

    def trial_step(step: str, answer):
        def take(client, *args):
            client.take(step)
            return answer
        return take

    monkeypatch.setattr(bench, "POLL_S", _PAUSE_S / 2)
    monkeypatch.setattr(bench, "PortAllocator", lambda: SimpleNamespace(
        take=lambda: SimpleNamespace(bus=0, release=lambda: None)))
    monkeypatch.setattr(bench.canbridge, "Bridge", Bridge)
    monkeypatch.setattr(bench.qemu, "Board", FakeBoard)
    monkeypatch.setattr(bench.tester, "run_flasher", run_flasher)
    monkeypatch.setattr(bench, "TaskStatsReader", lambda path: None)
    monkeypatch.setattr(bench.Bench, "_round_of_task_stats", staticmethod(lambda *args: None))
    monkeypatch.setattr(bench, "_wait_for_the_bridge", lambda bridge: None)
    monkeypatch.setattr(bench, "measure_node", lambda board, image, workdir: {"image": image})
    # The guest delivered every frame the bridge took from the bus since node A's start.
    monkeypatch.setattr(bench, "rx_delivered",
                        lambda board, image, workdir: fakes.bridges[-1].frames_in_synced)
    monkeypatch.setattr(bench, "mirror_of", lambda workdir, start=None: {"start": start})
    monkeypatch.setattr(bench.flasher_tool, "connect", connect)
    monkeypatch.setattr(bench.flasher_tool, "_wait_for_trial", trial_step(
        "wait_for_trial", SimpleNamespace(as_dict=lambda: {"slot": "B", "mode": "trial"})))
    monkeypatch.setattr(bench.diag, "read_version", trial_step("read_version", "2.0.0"))
    monkeypatch.setattr(bench.diag, "read_boot_info", trial_step(
        "boot_info_after", SimpleNamespace(as_dict=lambda: {"slot": "B",
                                                            "confirm_state": "CONFIRMED"})))
    programs = bench.Programs({"fcn_boot_cm3": tmp_path / "boot.elf"}, {}, "test")
    fakes.bench = bench.Bench(programs, tmp_path / "bench")
    fakes.bench.images = {"fcn_node_cm3_a": "node A", "fcn_node_cm3_b": "node B"}
    fakes.bench.pack = lambda payload, version: payload.encode()
    fakes.bench.flash_tool = lambda flash, command, image, name: flash.write_bytes(image)
    fakes.over_the_bus = lambda: fakes.bench.update_over_the_bus(
        tmp_path / "flash.bin", tmp_path, {"A": tmp_path / "a.img", "B": tmp_path / "b.img"})
    return fakes


@pytest.mark.parametrize("report, paused, stalled", [
    (_failed("timeout: no answer within 1 s"), True, True),
    (_failed("BlockingSendTimeout: the send did not end"), True, True),
    # The error of a stall with no pause of the guest, or a pause beside a negative response:
    # the run's own failure.
    (_failed("timeout: no answer within 1 s"), False, False),
    (_failed("NRC 0x72 generalProgrammingFailure", nrc=0x72), True, False),
], ids=["timeout-paused", "blocking-send-paused", "timeout-no-pause", "nrc-paused"])
def test_a_w4_flasher_failed_by_a_stall_is_host_stalled_with_its_console(
        w4_fakes, report, paused, stalled):
    w4_fakes.consoles = [_W4_CONSOLE]
    w4_fakes.flasher = [(2, report)]
    w4_fakes.flasher_pauses = paused
    with pytest.raises(bench.Refused) as refused:
        w4_fakes.over_the_bus()
    assert type(refused.value) is (bench.HostStalled if stalled else bench.Refused), refused.value
    assert ("paused and resumed 1 time(s)" in str(refused.value)) is stalled
    # The console goes with the refusal: attempt() reads its starts.
    assert refused.value.consoles == [_W4_CONSOLE]


def test_any_other_failure_of_a_w4_run_is_refused_with_its_console(w4_fakes):
    w4_fakes.consoles = [_W4_CONSOLE]
    w4_fakes.flasher = [(1, OSError("the flasher did not start"))]
    with pytest.raises(bench.Refused, match="OSError: the flasher did not start") as refused:
        w4_fakes.over_the_bus()
    assert type(refused.value) is bench.Refused
    assert refused.value.consoles == [_W4_CONSOLE]


_TIMEOUT = bench.TimeoutException("no answer")
_UNEXPECTED = bench.UnexpectedResponseException(SimpleNamespace(service=None), "a late answer")


@pytest.mark.parametrize("failed, error, paused, stalled", [
    ("ecu_reset", _TIMEOUT, {"ecu_reset"}, True),
    ("read_version", _UNEXPECTED, {"read_version"}, True),
    # A stall in the step before the failed one: its late frames reach the failed step.
    ("read_version", _TIMEOUT, {"wait_for_trial"}, True),
    # The error of a stall with only the pauses the run makes itself: the bench's stop of node
    # A (in every case), and the node's restart at the ECUReset, which ended before the second
    # SYNC, before the trial's steps began.
    ("ecu_reset", _TIMEOUT, set(), False),
    ("wait_for_trial", _TIMEOUT, set(), False),
    # A stall in a step before the one before the failed one, or beside an error no stall
    # gives.
    ("boot_info_after", _TIMEOUT, {"wait_for_trial"}, False),
    ("ecu_reset", ValueError("not the error of a stall"), {"ecu_reset"}, False),
], ids=["timeout-paused", "unexpected-paused", "paused-step-before", "only-the-stop-s-pause",
        "only-the-restart-s-pause", "paused-earlier-step", "other-paused"])
def test_a_w4_b_step_failed_by_a_stall_is_host_stalled_with_its_console(
        w4_fakes, failed, error, paused, stalled):
    w4_fakes.consoles = [_W4_CONSOLE]
    w4_fakes.flasher = [(0, _committed())]
    w4_fakes.client.errors = {failed: [error]}
    w4_fakes.client.pauses = paused
    with pytest.raises(bench.Refused) as refused:
        w4_fakes.over_the_bus()
    assert type(refused.value) is (bench.HostStalled if stalled else bench.Refused), refused.value
    assert type(error).__name__ in str(refused.value)
    assert (f"in its step {failed} " in str(refused.value)) is stalled
    assert refused.value.consoles == [_W4_CONSOLE]
    # The bridge had the pause of the bench's stop of node A, and after an ECUReset that of
    # the node's restart: neither made a stall.
    (bridge,) = w4_fakes.bridges
    assert len(bridge.pauses) == 1 + (failed != "ecu_reset") + len(paused)


def test_a_w4_run_that_committed_and_confirmed_gives_both_records(w4_fakes):
    w4_fakes.consoles = [_W4_CONSOLE]
    w4_fakes.flasher = [(0, _committed())]
    record_a, record_b, facts = w4_fakes.bench.w4(1)
    assert [[start["cause"] for start in power_on] for power_on in record_a["power_ons"]] == \
        [["POWER_ON"]]
    assert [[start["cause"] for start in power_on] for power_on in record_b["power_ons"]] == \
        [["REQUESTED"]]
    assert (record_a["node"]["image"], record_b["node"]["image"]) == ("node A", "node B")
    assert record_b["node"]["mirror"] == {"start": 2}
    # One power-on, two records: W4/B's boot record is the power-on's second start.
    assert (record_b["first_start"], record_b["confirmed_by"]) == (2, "routine")
    assert [(record["workload"], record["power_on"], record["start"], record["reset_cause"])
            for record in bench.boot_records_of({"W4/A": {"runs": [record_a]},
                                                 "W4/B": {"runs": [record_b]}})] == [
        ("W4/A", 1, 1, "POWER_ON"), ("W4/B", 1, 2, "REQUESTED")]
    assert facts["flasher"]["result"] == "committed"
    assert (facts["trial"]["version_read"], facts["trial"]["confirmed_by"]) == ("2.0.0",
                                                                                "routine")
    assert "max_guest_silence_s" not in facts["bridge"]
    # W4/B counts the frames after the second SYNC only: the tester's five requests after the
    # ECUReset, of the six the guest delivered since node A's start (the fake's count).
    assert facts["reception"] == {"W4/A": {"rx_delivered": 0, "frames_in_synced": 0},
                                  "W4/B": {"rx_delivered": 6, "frames_in_synced": 5}}
    assert w4_fakes.bench.repeated == []


def test_a_w4_run_whose_trial_did_not_receive_every_frame_is_refused(w4_fakes, monkeypatch):
    w4_fakes.consoles = [_W4_CONSOLE]
    w4_fakes.flasher = [(0, _committed())]
    monkeypatch.setattr(bench, "rx_delivered", lambda board, image, workdir: (
        0 if image == "node A" else 4))
    with pytest.raises(bench.Refused, match=re.escape(
            "W4 did not exercise the paths it reports: W4/B: the guest delivered 4 frames of "
            "the 5 the bridge took from the bus")):
        w4_fakes.over_the_bus()


@pytest.mark.parametrize("first", ["watchdog", "flasher-stall", "reset-leg-stall"])
def test_a_w4_run_is_repeated_once_after_a_watchdog_start_or_a_stall(w4_fakes, first):
    """Bench.w4() through attempt(): a run that a WATCHDOG start broke (its flasher failed with
    a negative response, its console shows the start), or that a stall failed in the flasher or
    in W4/B's steps, is repeated once; a second such run refuses W4."""
    failed = {"watchdog": (2, _failed("NRC 0x72", nrc=0x72)),
              "flasher-stall": (2, _failed("timeout: no answer within 1 s")),
              "reset-leg-stall": (0, _committed())}[first]
    stall = bench.TimeoutException("no answer to 11 01") if first == "reset-leg-stall" else None
    console = _W4_WATCHDOG if first == "watchdog" else _W4_CONSOLE
    # A stall of the host in the flasher and in the ECUReset of every run.
    w4_fakes.flasher_pauses = True
    w4_fakes.client.pauses = {"ecu_reset"}
    w4_fakes.consoles = [console, _W4_CONSOLE]
    w4_fakes.flasher = [failed, (0, _committed())]
    w4_fakes.client.errors = {"ecu_reset": [stall]}
    record_a, record_b, facts = w4_fakes.bench.w4(1)
    assert len(w4_fakes.boards) == 2 and facts["flasher"]["result"] == "committed"
    assert record_b["node"]["image"] == "node B"
    (repeated,) = w4_fakes.bench.repeated
    assert repeated == {"run": "W4 run 1",
                        "starts": [start.cause for start in bench.parse_starts(console)],
                        "files": str(w4_fakes.bench.root / "W4" / "run1")}

    # Twice in a row: W4 is refused, with no third run.
    w4_fakes.boards.clear()
    w4_fakes.consoles = [console, console]
    w4_fakes.flasher = [failed, failed]
    w4_fakes.client.errors = {"ecu_reset": [stall, stall]}
    with pytest.raises(bench.Refused, match="W4 run 2: "):
        w4_fakes.bench.w4(2)
    assert len(w4_fakes.boards) == 2 and len(w4_fakes.bench.repeated) == 2


# ------------------------------------------------ W5's run, with fakes for QEMU, the bridge and SIM


@pytest.fixture
def w5_fakes(monkeypatch, tmp_path):
    """A Bench whose W5 runs on fakes: the n-th board shows consoles[n]; the bridge records what
    is armed and when, and answers it as `reply` says; the sim port's can.status is `status`,
    the stopped guest's monitor `monitor` and its bus-off count `bus_off_events`. No QEMU, no
    bus."""
    fakes = SimpleNamespace(consoles=[], boards=[], events=[], reply={"tx_errors": "32"},
                            status={"bus_off": 1, "state": "active", "tec": 0, "rec": 0,
                                    "tx_failed": 32, "tx": 900},
                            monitor={"state": "CONFIRMED", "periods_needed": 50,
                                     "bus_off_periods": 1, "unacked_periods": 1,
                                     "not_active_periods": 2, "requested_period": 52,
                                     "window_restarts": 0, "tx_acked": 800},
                            bus_off_events=1, sim_ports=[])

    class Bridge:
        def __init__(self, spec: str, directory, sim_port: int = 0) -> None:
            fakes.sim_ports.append(sim_port)
            self.connected = True
            self.uart1_path = directory / "uart1.bin"
            self.armed: list[tuple[int, str]] = []

        def __enter__(self):
            return self

        def __exit__(self, *exc) -> bool:
            return False

        def chardev_args(self) -> list[str]:
            return []

        def arm_on_sync(self, start: int, commands) -> None:
            fakes.events.append("armed")
            self.armed += [(start, command) for command in commands]

        def at_sync(self) -> list:
            return [bench.canbridge.AtSync(start, command, False, fakes.reply,
                                           None if fakes.reply else "the node refused it")
                    for start, command in self.armed]

        def counters(self) -> dict:
            return {"syncs": 1, "starts": 1, "max_guest_silence_s": 0.5}

    class FakeBoard:
        def __init__(self, *args, **kwargs) -> None:
            self.console = fakes.consoles[len(fakes.boards)]
            fakes.boards.append(self)

        def start(self) -> None:
            fakes.events.append("started")

        def kill(self) -> None:
            pass

        def stop(self) -> None:
            fakes.events.append("stopped")

        def running(self) -> bool:
            return True

        def wait_for(self, pattern: str, timeout: float):
            return SimpleNamespace(ended="matched")

        def uart0(self) -> str:
            return self.console

    @contextlib.contextmanager
    def sim_control(port: int, timeout: float):
        fakes.events.append(f"can.status on {port}")
        yield SimpleNamespace(can_status=lambda: dict(fakes.status))

    monkeypatch.setattr(bench, "PortAllocator", lambda: SimpleNamespace(
        take=lambda: SimpleNamespace(bus=0, sim=16, release=lambda: None)))
    monkeypatch.setattr(bench.canbridge, "Bridge", Bridge)
    monkeypatch.setattr(bench.qemu, "Board", FakeBoard)
    monkeypatch.setattr(bench.simctl, "SimControl", sim_control)
    monkeypatch.setattr(bench, "TaskStatsReader", lambda path: None)
    monkeypatch.setattr(bench.Bench, "_round_of_task_stats", staticmethod(lambda *args: None))
    # The running guest's monitor has recorded the confirm; the stopped guest's is `monitor`.
    monkeypatch.setattr(bench.cm3node, "read_update_monitor", lambda board, image, scratch: (
        dict(fakes.monitor) if "stopped" in fakes.events else {"state": "CONFIRMED"}))
    monkeypatch.setattr(bench.cm3node, "read_can_stats", lambda board, image, scratch: {
        "bus_off_events": fakes.bus_off_events})
    monkeypatch.setattr(bench, "measure_node", lambda board, image, workdir: {"image": image})
    monkeypatch.setattr(bench, "mirror_of", lambda workdir, start=None: {"start": start})
    programs = bench.Programs({"fcn_boot_cm3": tmp_path / "boot.elf"}, {}, "test")
    fakes.bench = bench.Bench(programs, tmp_path / "bench")
    fakes.bench.images = {"fcn_node_cm3_a": "node A", "fcn_node_cm3_b": "node B"}
    fakes.bench.pack = lambda payload, version: payload.encode()
    fakes.bench.flash_tool = lambda flash, command, image, name: flash.write_bytes(image)
    return fakes


_W5_CONSOLE = _START.format("POWER_ON")


def test_a_w5_run_arms_the_injection_before_qemu_and_keeps_what_the_trial_counted(w5_fakes):
    w5_fakes.consoles = [_W5_CONSOLE]
    record, facts = w5_fakes.bench.w5(1)
    # Armed before QEMU started, so the first start's SYNC cannot come first; can.status on the
    # block's sim port before the stop.
    assert w5_fakes.events == ["armed", "started", "can.status on 16", "stopped"]
    assert w5_fakes.sim_ports == [16]
    assert [[start["cause"] for start in power_on] for power_on in record["power_ons"]] == \
        [["POWER_ON"]]
    assert record["node"] == {"image": "node B", "mirror": {"start": None}}
    assert facts["injection"] == [{"start": 1, "command": "can.inject tx 32",
                                   "reply": {"tx_errors": "32"}, "error": None}]
    # What W5 keeps of the monitor and of can.status, and the stopped guest's bus-off count.
    assert facts["monitor"] == {key: w5_fakes.monitor[key] for key in bench.W5_MONITOR}
    assert "tx_acked" not in facts["monitor"] and "tx" not in facts["can"]
    assert facts["can"] == {"bus_off": 1, "state": "active", "tec": 0, "rec": 0, "tx_failed": 32,
                            "bus_off_events": 1}
    assert facts["bridge"] == {"syncs": 1, "starts": 1}
    assert bench.w5_not_exercised(facts) == []
    assert w5_fakes.bench.repeated == []


@pytest.mark.parametrize("broken, why", [
    ({"monitor": {"bus_off_periods": 0}}, "bus_off_periods 0, not >= 1"),
    ({"monitor": {"state": "WAITING"}}, "the trial ended WAITING, not CONFIRMED"),
    ({"reply": None}, "the armed 'can.inject tx 32' was not carried out"),
])
def test_a_w5_run_that_saw_no_bus_off_is_refused_with_its_console(w5_fakes, broken, why):
    w5_fakes.consoles = [_W5_CONSOLE]
    w5_fakes.monitor.update(broken.get("monitor", {}))
    if "reply" in broken:
        w5_fakes.reply = broken["reply"]
    with pytest.raises(bench.Refused, match=re.escape(
            f"W5 run 1: W5 did not exercise the paths it reports: {why}")):
        w5_fakes.bench.w5(1)
    # Not repeated: only a WATCHDOG start is (W5 runs no flasher).
    assert len(w5_fakes.boards) == 1 and w5_fakes.bench.repeated == []
