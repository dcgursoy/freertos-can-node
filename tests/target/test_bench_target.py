# SPDX-License-Identifier: MIT
"""bench/target.py in its --quick mode, on the cm3 build as it is (--no-build), into the test's
work directory: a result of the right schema, tied to the tree by every binary's and every
console's build id, whose stack, boot and size figures agree with each other, and in which no
figure outside "qemu" is a time (QEMU runs without -icount), and whose lib/boot objects, linked,
add up to that library's row in each program. Its W4, an update of node A over the bus, ran the
deep paths of can_rx, diag and flash: the flasher committed the whole image with its check ok,
the trial ended CONFIRMED, and both images were measured (W4/A, W4/B; W4/B's mirror node B's
alone). Its W5, a trial through an injected bus-off: the bridge's armed injection was carried
out behind the trial's first SYNC, the controller went bus off once and recovered, the update
monitor counted the period with the bus-off and the trial confirmed only a whole window after
it; the bench writes a result only then (the rule that bench/target.py's check_exercised()
applies, which tests/python/test_target_analysis.py shows refusing a W4 or a W5 that did not
exercise its paths). And the refusal before anything is measured of a program that is not the
tree's build:
node A's ELF or the faulting payload's ELF with another build id, the faulting payload's raw
bytes not its ELF's, an object file of lib/boot not its member of the archive, the model's
driver object not the code its compile command makes, or a link map missing. No figure is
judged against a bound: the figures are the node's, and the bench's own run is what this
tests."""
from __future__ import annotations

import json
import math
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

#: A bound, not a tolerance: a quick run (22 s of guest time in W1, the rest in W2, W3, W4's
#: update over the bus, W5's trial through a bus-off and the QEMU loop) took 65 to 140 s of the
#: host in the runs measured on the development laptop before W5, shared with other jobs, and
#: about 70 s in the first runs with W5 (host time, never a figure).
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
#: W4's two records and what each one covered (bench/target.py, W4_COVERED_BY), and W4/B's
#: when its trial confirmed itself before the routine (W4_B_CONFIRMED_BY_NODE).
W4_COVERED_BY = {"W4/A": "download, check, commit (image A)",
                 "W4/B": "ECUReset, trial start, UDS reads, routine confirm (image B)"}
W4_B_CONFIRMED_BY_NODE = ("ECUReset, trial start, UDS reads, the trial's own confirm (image B; "
                          "the routine answered 7F 31 22 in run(s) 1)")
#: W5's record and what it covered (bench/target.py, W5_COVERED_BY).
W5_COVERED_BY = {"W5": "bus-off and recovery in a trial (image B)"}
#: W5's stimulus: 32 destroyed transmissions, 8 each on the transmit error counter, one bus-off.
W5_INJECTED = 32
#: The workloads of a quick result, each one node run.
WORKLOADS = {"W1", "W2", "W3", "W4/A", "W4/B", "W5"}
#: The controller model's objects as the cm3 build's compile commands name them (bench/target.py,
#: MODEL_OBJECTS), and sh_flags' SHF_EXECINSTR, a section of code.
MODEL_OBJECTS = ("platform/cm3/CMakeFiles/fcn_cm3_node.dir/cm3_can.c.obj",
                 "lib/can/CMakeFiles/fcn_can.dir/can_ctrl.c.obj")
SHF_EXECINSTR = 0x4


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
    # W5's stimulus as the result records it: what the bridge armed, and the images it ran.
    assert result["config"]["w5"] == {"armed_at_first_sync": "can.inject tx 32",
                                      "node_a_version": "1.0.0", "trial_version": "2.0.0"}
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
    # faulting payload, one node; the loop: boot and payload; W4: boot and node A, then after
    # the ECUReset boot and node B; W5: boot and node B.
    assert len(reported) == 2 + 4 + 8 + 2 + 4 + 2
    assert set(reported.values()) == {build["tree"]}
    assert sum("(payload)" in key for key in reported if key.startswith("W3 ")) == 3

    # No time anywhere but under "qemu", which says what it is.
    assert time_units_outside_qemu(result) == []

    # W4 exercised the deep paths of can_rx, diag and flash (the bench writes a result only
    # then), so no task is marked; each says what W4's records covered. The confirm's CAN
    # conditions stay the model's verdict on a bus nobody disturbs, the model acknowledging the
    # node's frames (docs/target.md, The CAN controller model and its UART1 wire), which the
    # result says; and that W1 to W3 have the node alone on its modelled bus.
    assert "acknowledges the node's frames" in result["not_exercised"]
    assert "a bus nobody disturbs" in result["not_exercised"]
    assert "W4" in result["not_exercised"] and "W5" in result["not_exercised"]
    assert "alone on its modelled bus" in result["host_timing_note"]
    assert "W4" in result["host_timing_note"] and "W5" in result["host_timing_note"]
    # What the bus of these runs is not, in place of the "no bus" marks.
    assert result["limits"] == ["bus timing is the model's in QEMU real time, not a figure",
                                "no bus load or flood on the target",
                                "acknowledgement is modelled, as on the host"]
    assert [task for task, entry in result["stacks"].items() if "not_exercised" in entry] == []
    # W4/B names the routine's confirm only if the routine confirmed the trial.
    covered = {**W4_COVERED_BY, **W5_COVERED_BY}
    if result["w4"]["runs"][0]["trial"]["confirmed_by"] != "routine":
        covered["W4/B"] = W4_B_CONFIRMED_BY_NODE
    assert all(entry["covered_by"] == covered for entry in result["stacks"].values())

    # W4: the flasher (--slow-link --no-reset, --slot-a/--slot-b) committed node 2.0.0 into
    # slot B, whole, its every step ok; the trial was found, read and confirmed.
    (w4,) = result["w4"]["runs"]
    flasher = w4["flasher"]
    assert (flasher["result"], flasher["failed_step"], flasher["nrcs"]) == ("committed", None, {})
    assert list(flasher["steps_ok"]) == [
        "boot_info", "linked_slot", "default_session", "extended_session",
        "programming_session", "erase", "request_download", "transfer", "transfer_exit",
        "check"] and all(flasher["steps_ok"].values()), flasher
    assert flasher["blocks"] == math.ceil(flasher["bytes"] / 1024) == \
        flasher["blocks_answered"] > 0, flasher
    assert flasher["bytes"] == target_build["node_b"].stat().st_size + 256
    chosen = flasher["chosen_image"]
    assert (chosen["slot"], chosen["linked_slot"], chosen["version"]) == ("B", "B", "2.0.0")
    trial = w4["trial"]
    assert (trial["boot_info_trial"]["slot"], trial["boot_info_trial"]["mode"]) == ("B", "trial")
    assert trial["version_read"] == "2.0.0"
    assert trial["confirmed_by"] in ("routine", "node"), trial
    assert trial["boot_info_after"]["confirm_state"] == "CONFIRMED", trial
    bridge = w4["bridge"]
    assert (bridge["starts"], bridge["link_bad"]) == (2, 0), bridge
    assert (bridge["transport_overflow"], bridge["bus_rx_overflow"]) == (0, 0), bridge
    assert "max_guest_silence_s" not in bridge
    # Each start's guest delivered every frame the bridge took from the bus for it (the
    # bench's condition for a result), and W4/B's are part of the bridge's whole count.
    reception = w4["reception"]
    assert all(counts["frames_in_synced"] > 0
               and counts["rx_delivered"] >= counts["frames_in_synced"]
               for counts in reception.values()) and set(reception) == {"W4/A", "W4/B"}
    assert reception["W4/A"]["frames_in_synced"] + reception["W4/B"]["frames_in_synced"] <= \
        bridge["frames_in_synced"], (reception, bridge)
    # Node A received the download: its counts at the stop (W4/A), and node B its requests.
    a_node = result["workloads"]["W4/A"]["runs"][0]["node"]
    b_node = result["workloads"]["W4/B"]["runs"][0]["node"]
    assert a_node["mirror"]["frames"] > 0 and b_node["mirror"]["frames"] > 0
    assert a_node["stacks_b"]["flash"]["peak"] > 0
    # Each record's mirror is its own image's: W4/B's starts at node B's start, so it holds no
    # frame of node A (whose BMS_NodeInfo names slot A and the power-on).
    assert {(info["active_slot"], info["reset_cause"])
            for info in a_node["mirror"]["node_info"]} == {("A", "POWER_ON")}, a_node["mirror"]
    assert {(info["active_slot"], info["reset_cause"])
            for info in b_node["mirror"]["node_info"]} == {("B", "REQUESTED")}, b_node["mirror"]

    # W5: the injection armed behind the trial's first SYNC was carried out, once; the
    # controller went bus off once (32 destroyed attempts of 8 each take TEC above 255) and is
    # back to error active with both counters 0; the monitor counted the period that saw the
    # bus-off, and the trial asked for its confirm no earlier than a whole window after it,
    # confirmed by its own window (no tester on W5's bus).
    (w5,) = result["w5"]["runs"]
    assert w5["injection"] == [{"start": 1, "command": f"can.inject tx {W5_INJECTED}",
                                "reply": {"tx_errors": str(W5_INJECTED)}, "error": None}], w5
    monitor = w5["monitor"]
    assert monitor["state"] == "CONFIRMED" and monitor["bus_off_periods"] >= 1, monitor
    assert monitor["requested_period"] >= monitor["periods_needed"] + monitor["bus_off_periods"], \
        monitor
    assert w5["can"] == {"bus_off": 1, "state": "active", "tec": 0, "rec": 0,
                         "tx_failed": W5_INJECTED, "bus_off_events": 1}, w5["can"]
    w5_bridge = w5["bridge"]
    assert (w5_bridge["starts"], w5_bridge["armed"], w5_bridge["held_faults"],
            w5_bridge["link_bad"]) == (1, 1, 0, 0), w5_bridge
    assert w5_bridge["sims"] == w5_bridge["sim_done"] and w5_bridge["sim_expired"] == 0, w5_bridge
    assert "max_guest_silence_s" not in w5_bridge
    w5_node = result["workloads"]["W5"]["runs"][0]["node"]
    assert {(info["active_slot"], info["reset_cause"])
            for info in w5_node["mirror"]["node_info"]} == {("B", "POWER_ON")}, w5_node["mirror"]
    assert "NOT of the node" in result["qemu"]["note"]
    assert result["qemu"]["instructions_per_virtual_us"]["n"] == len(result["qemu"]["loops"]) > 0

    # Stacks: every task, both methods, the margin as bench/target.py defines it.
    stacks = result["stacks"]
    assert list(stacks) == list(cm3node.TASK_STACKS)
    for task, entry in stacks.items():
        assert len(entry["runs"]) == 6  # one node run of each workload, two of W4
        assert 0 < entry["peak_a_bytes"]["max"] <= entry["peak_b_bytes"]["max"] \
            < entry["configured_bytes"], (task, entry)
        assert all(0 <= d <= cm3node.STACK_TOLERANCE
                   for d in entry["b_minus_a_bytes"]["per_run"]), (task, entry)
        assert entry["margin_bytes"] == entry["configured_bytes"] - entry["max_peak_bytes"] - 64
        # The spread is per workload, never across two: one run of each here, so 0.
        assert set(entry["peak_a_bytes"]["by_workload"]) == WORKLOADS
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
    assert set(msp["by_workload"]) == WORKLOADS
    assert msp["pre_m8_handler_peak"]["bytes"] == 224
    # The model's static chain, counted on the build's own code: each handler that runs a pass
    # reaches lib/can's model through it.
    chain = msp["model_static_chain_bytes"]
    assert {"IRQ31_Handler", "TIMER1_Handler", "UART1_RX_Handler"} <= set(chain["by_entry"])
    assert all(chain["by_entry"][name]["chain"][:2] == [name, "pass"]
               and any(f.startswith("can_ctrl_") for f in chain["by_entry"][name]["chain"])
               for name in ("IRQ31_Handler", "TIMER1_Handler", "UART1_RX_Handler")), chain
    assert 0 < chain["max"] < msp["size_bytes"] and chain["not_static"] == []

    # The node's counters: no log line or wire packet dropped, frames completed, each one a frame
    # the model sent at its first attempt (the model acknowledges them, on a bus nobody disturbs,
    # with or without the bridge of W4), but in W5, whose first 32 attempts were destroyed. Each
    # run's stop can fall inside a pass, between a TX_DONE's count and the copy of the model's
    # count: done may lead by up to a pass's completions (cm3node.read_can_stats).
    counters = result["counters"]
    assert counters["log"]["dropped_lines"]["max"] == 0
    assert counters["can"]["wire_tx_dropped"]["max"] == 0
    assert min(counters["can"]["done"]["per_run"]) > 0
    can = counters["can"]
    runs = list(zip(can["done"]["per_run"], can["model_tx_frames"]["per_run"], strict=True))
    assert all(0 <= done - model <= cm3node.CAN_TX_MAILBOXES for done, model in runs), runs
    assert {name: found["max"] for name, found in
            counters["can"]["tx_attempts_failed"]["by_workload"].items()} == \
        {**dict.fromkeys(WORKLOADS - {"W5"}, 0), "W5": W5_INJECTED}

    # The bootloader's peak in each case, and the boot records of every start.
    cases = result["bootloader"]["cases"]
    assert set(cases) == {"factory adopt", "confirmed", "trial", "rollback"}
    assert all(0 < entry["max"] < result["bootloader"]["stack_bytes"] for entry in cases.values())
    records = [(r["workload"], r["reset_cause"], r["case"], r["slot"], r["mode"], r["attempt"],
                r["event"], r["vtor_at_entry"]) for r in result["boot_records"]]
    # W4's one power-on is two records: W4/B's start is its second.
    assert [(r["workload"], r["power_on"], r["start"]) for r in result["boot_records"]
            if r["workload"].startswith("W4")] == [("W4/A", 1, 1), ("W4/B", 1, 2)]
    assert records == [
        ("W1", "POWER_ON", "factory adopt", "A", "confirmed", 0, "adopt", "0x21002100"),
        ("W2", "POWER_ON", "trial", "B", "trial", 1, "none", "0x21102100"),
        ("W2", "POWER_ON", "confirmed", "B", "confirmed", 0, "none", "0x21102100"),
        ("W3", "POWER_ON", "trial", "B", "trial", 1, "none", "0x21102100"),
        ("W3", "IMAGE_FAULT", "trial", "B", "trial", 2, "none", "0x21102100"),
        ("W3", "IMAGE_FAULT", "trial", "B", "trial", 3, "none", "0x21102100"),
        ("W3", "IMAGE_FAULT", "rollback", "A", "confirmed", 0, "rollback", "0x21002100"),
        ("W4/A", "POWER_ON", "confirmed", "A", "confirmed", 0, "none", "0x21002100"),
        ("W4/B", "REQUESTED", "trial", "B", "trial", 1, "none", "0x21102100"),
        ("W5", "POWER_ON", "trial", "B", "trial", 1, "none", "0x21102100")]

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
    member of the archive), the controller model's driver object with one byte of its code
    changed (no longer the code its compile command makes), or node B's link map missing. The
    stale file."""
    build = paths.build_root() / "cm3"
    boot_dir = build / "lib" / "boot"
    sources = {
        # The model's two objects and the commands that compiled them (bench/target.py,
        # MODEL_OBJECTS): the bench compiles them again for their static chain.
        **{build / relative: root / "cm3" / relative
           for relative in ("compile_commands.json", *MODEL_OBJECTS)},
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
    if stale == "model object":
        program = root / "cm3" / MODEL_OBJECTS[0]
        image = elf.read(program)
        code = next(section for section in image.sections
                    if section.flags & SHF_EXECINSTR and section.size)
        data = bytearray(program.read_bytes())
        data[code.offset] ^= 0xFF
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
    ("model object", results.EXIT_BUILD_MISMATCH,
     "{path} is not the code its compile command makes"),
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
    # Refused before the first run: no QEMU started, no result. The model's objects are compiled
    # again in the run's work directory, so that refusal leaves the directory with only them.
    assert "run 1 of" not in done.stdout
    if stale == "model object":
        (workdir_of_run,) = (root / "bench" / "target").iterdir()
        assert [entry.name for entry in workdir_of_run.iterdir()] == ["stack_usage"]
    else:
        assert not (root / "bench").exists()
    assert not (out / "target.json").exists()
