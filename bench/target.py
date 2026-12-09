#!/usr/bin/env python3
"""Measure the node and its bootloader on QEMU's Cortex-M3 (mps2-an385): every task's stack
high-water mark by two methods, the main stack's, the bootloader's, heap_4's minimum ever free,
the log ring's and the CAN controller's counts, the sizes of the programs against their memory
budgets, the boot records of every start, and one labelled figure of QEMU itself.

QEMU runs without -icount, as fast as the host lets it, so NO FIGURE HERE IS A TIME, apart from
the one figure under "qemu", which is QEMU's and never the node's (see THE QEMU FIGURE). Times
pace a run (the guest seconds a workload runs, the waits for a console line); none is written.
docs/measurements.md says what each figure is and what it is not.

THE WORKLOADS, each --runs times (default 5), each run a new flash file and new QEMU processes,
every process a power-on of the board (fcn_tools.qemu) and its end a power-off:
  W1  node A in lib/boot's factory state (fcn_tools.flash.factory_state(): no record), adopted
      by the bootloader, running --seconds of guest time (default 60: the tick count wraps at
      20 s, config/cm3/FreeRTOSConfig.h), then measured;
  W2  node A by `fcn_flash factory`, node B staged behind it by `fcn_flash stage`; the trial of
      node B confirms itself after its 5 s window and runs on until "alive: W2_ALIVE s", then is
      measured (so that a whole round of BMS_TaskStats follows the confirm); a second power-on
      starts node B as the confirmed image (its boot record and the bootloader's peak);
  W3  node A by `fcn_flash factory`, the test payload that faults (tests/cm3/payload) staged
      behind it; the trial faults in each of its 3 attempts, the bootloader rolls it back, and
      node A runs until "alive: W3_ALIVE s", then is measured;
  W4  an update over the bus: node A by `fcn_flash factory`, powered on with UART1 on a UDP CAN
      bus of its own through the bridge (fcn_tools.canbridge, as the target tests' bridged()
      runs); once the bridge has synced the node, the flasher (python -m fcn_tools.flasher, as
      tester.run_flasher() runs it) downloads node 2.0.0 with --slow-link --no-reset and
      --slot-a/--slot-b: node A's can_rx, diag and flash tasks take the transfer, check it and
      commit it, and the flasher has ended (no session of a tester is open) when the node
      has sent a round of BMS_TaskStats after the commit (every task once): the CPU is stopped
      and node A measured, W4/A, before the reset that would repaint its stacks (method B reads
      the paint; the slot writer's deepest calls run only in this image). Then the CPU runs
      again and the bench, a tester through fcn_tools.diag, asks for the ECUReset (11 01, which
      every session takes: the flasher left the programming session open, or S3server ended
      it), waits for the bridge's SYNC of the node's next start, polls 22 FD 00 until the trial
      of slot B answers (the flasher's own wait_for_trial), reads its version, and confirms it
      (10 03, 31 01 F0 00; 7F 31 22 is taken when the trial confirmed itself first, as the
      flasher takes it) and reads 22 FD 00 again; after the next round of BMS_TaskStats the
      trial is measured, W4/B, and the board powered off. Recorded, never a time: the
      flasher's result, its steps and their outcomes, the NRCs, the bytes and blocks of the
      download and the image it chose; the trial's boot information and who confirmed it; the
      bridge's counters. W4/B's mirror is the stream from node B's start on (start_offsets()),
      and its boot record is start 2 of W4's power-on. A run that failed by a stall of the
      host is repeated once, as one with an unexpected WATCHDOG start is: its flasher failed
      in a step by the error of a stall with a pause of the guest's bytes it resumed from in
      that step or the one before it (fcn_tools.tester.host_stall()), or one of the bench's
      own W4/B steps failed by such an error (RESET_LEG_STALL_ERRORS) with such a pause in it
      or the step before it (StepWindow). The pauses W4 makes itself are none of them: W4/B's
      window opens only once the guest has written again after the bench's stop of node A,
      and its steps after the ECUReset only once the bridge has synced the node's restart;
  W5  a bus-off and its recovery in a trial: node A by `fcn_flash factory`, node B staged behind
      it, powered on with UART1 on a UDP CAN bus of its own through the bridge, which has
      "can.inject tx 32" armed behind the first SYNC (canbridge.Bridge.arm_on_sync()), so that
      the guest's controller model destroys the trial's first 32 transmissions: 32 errors of 8
      take the transmit error counter above 255, and the controller goes bus off once
      (app/update.h, WHY 5 SECONDS). The node's transmit task takes it through the hold-off and
      the restart, the controller is error active again, and the trial confirms itself by its
      own window once its periods are healthy again (no tester on the bus). When the console
      shows that confirm and the health task's monitor has recorded it, the bench waits for a
      round of BMS_TaskStats, reads can.status on the bridge's sim port, stops the CPU and
      measures node B. Recorded, never a time: the bridge's answer to the injection, the
      update monitor (its state, periods_needed, bus_off_periods, unacked_periods,
      not_active_periods, requested_period and window_restarts: w5.monitor), the
      controller's bus-off count and state (can.status's bus_off, state, tec, rec and
      tx_failed, and the stopped guest's bus_off_events: w5.can), and the bridge's counters.
      A run with an unexpected WATCHDOG start is repeated once; W5 runs no flasher, so no
      stall of the host is excused.

MEASURED AT THE END OF A NODE RUN. The CPU is stopped over QMP and the host copies out of the
guest (QMP memsave), as fcn_tools.cm3node reads them:
  stacks, method A  the node's own high-water mark of each task (plat_stack_task(), the kernel's
                    uxTaskGetStackHighWaterMark(), the figure plat_stack_report() gives for the
                    task), from the last BMS_TaskStats of each task in
                    the UART1 mirror. Not the stack report that plat_reset() prints: that comes
                    only before a reset, and a run here ends in a power-off, as the node's runs
                    do (a reset at the end would be a path the node never takes by itself);
  stacks, method B  each task's stack copied out and scanned for the kernel's 0xA5 paint;
  main stack        main()'s peak before the scheduler as the node recorded it, and the
                    handlers' peak since, from the paint of the copied main stack; next to
                    them GCC's static chain of the controller model's handlers, a count taken
                    before the first run, not a measurement (msp.model_static_chain_bytes,
                    model_chain_of());
  counters         the log ring's lines, drops and peak, the CAN controller's counts and heap_4's
                    free and minimum ever free bytes: the node's own counters (those of
                    plat_reset()'s "counts:" and "can model:" lines), copied out for the same
                    reason. heap_4 sets its heap up at the first allocation: of a run that never
                    allocated, the result keeps the counters as read (0) and gives no minimum
                    (HEAP_NOTE).
For every task: the configured bytes, the peak by A and by B in each run, the maximum over all
runs, per workload the maximum and the spread (max - min over that workload's runs: the
repeatability; the workloads differ in what they run, so no spread pools them), and the margin,
configured - maximum peak - 64 B (the 64 B are an exception frame and the port's context save,
which may not have landed at the deepest point). A margin below 0, of a task, the main stack or
the bootloader in any case, is a finding: the result is written with it (margins_below_zero)
and the exit status is 5 (EXIT_FINDINGS), as updates.py and power_loss.py do, so that
run_all.py stops there; it is never hidden. The two methods must agree in every
run, A <= B <= A + 64 (B is read after A's last frame; after it a task can push an exception
frame and the context the port saves without reaching deeper code, cm3node.STACK_TOLERANCE), as
tests/target/test_node_cm3.py asserts: a run in which they do not means one method read the
wrong thing, and no result is written. Each task's record says what its peaks covered
(covered_by: W4/A's download, check and commit, W4/B's reset into the trial and its confirm,
W5's bus-off and recovery in a trial).

WHAT W4 AND W5 EXERCISED. W1 to W3 run without a bridge, the node alone on its modelled bus, so
the deep paths of can_rx, diag and flash (reception, ISO-TP and UDS, a download and the slot
writer) run in W4 only, and a bus-off in W5 only. A result is written only if every W4 run and
every W5 run exercised them (check_exercised()). W4 (w4_not_exercised()): the flasher's result
is "committed" (its transfer and check steps ok), its check step ok, the blocks it planned the
image's size in blocks of W4_BLOCK_DATA bytes (the node's block length) and each of them
answered, the trial read as node 2.0.0 and ended CONFIRMED in slot B, and in each of W4's two
starts the guest put into its receive FIFO (cm3_can's rx_delivered at the stop) at least the
frames the bridge took from the bus for that start (frames_in_synced: for W4/A all of them
until the stop, for W4/B those after the second SYNC, since the ONLINE of a start empties the
bridge's queue of the frames before it). W5 (w5_not_exercised()): the guest carried out the
armed injection (the bridge's answer tx_errors=32), the monitor counted at least one period
with a bus-off (bus_off_periods >= 1), and the trial ended CONFIRMED. Otherwise the bench exits
with status 1 and writes nothing. A run is refused inside its workload, in words that name it
("W5 run 1: W5 did not exercise the paths it reports: ...", or W4's); check_exercised() checks
the whole result once more ("W4/W5 did not exercise the paths it reports"), which also refuses
a result without a W4 or a W5 run. So no task of a result carries a mark of what did not run
(NOT_EXERCISED is the mark of a result without W4, which the bench no longer makes), and the
result's limits say what the bus of these runs is not (LIMITS).

THE BOOTLOADER prints its own stack peak at every jump ("I boot: stack peak <n> of <m> bytes").
Each start is put in one case by its select line: factory adopt, confirmed, trial, rollback.

SIZES, taken before the first run (a missing link map refuses the bench at once, exit status 1
as a missing ELF; one that is not its ELF's as well). `arm-none-eabi-size -A` of each ELF; per
library, the bytes its .text, .rodata, .data and .bss input sections occupy, from the link map
(the preset's flags), with the mergeable strings and constants of all libraries in one row of
their own, since ld merges them (library_sizes()); lib/boot's objects one by one, as compiled
(`arm-none-eabi-size` of each object file) and as linked into each program (objects_of()); the
largest .bss symbols; and the use of each region against its budget: BOOT 64 KiB (the
bootloader's loaded bytes), RAM 127.75 KiB (.data, .bss and the main stack, per program), and a
slot's payload, 1 MiB - 256 (per node image).

BOOT RECORDS. Per start: the reset cause, the select line, and the image's hand-off as the image
logged it (slot, mode, attempt, image, event) with its VTOR at entry; per node run, the
BMS_BootInfo and BMS_NodeInfo the mirror carried. Functional facts, no times.

THE QEMU FIGURE. The test payload "loop" runs a loop of a known number of instructions (subs and
bne, 2 per iteration) against timer 0 (25 MHz) and logs the counts; instructions per virtual
microsecond follow. It is stored under "qemu" with its note: it is how fast QEMU ran guest code on
this host, the measured reason why no time of the node is a figure, never a figure of the node.

PROVENANCE. The binaries are the bootloader ELF, both node ELFs, the ELFs of the two test
payloads it starts (loop, and fault for W3) and the host's fcn_flash; an Arm ELF's build id is
read from its fcn_build_id symbol (results.binary_build_id()). The bench refuses (exit status 4)
before it measures anything if one of them, or the bench script, is not the tree's, if a raw
payload it packs is not the loaded bytes of its checked ELF, or if an object file of lib/boot is
not its member of the archive the link maps name, or that archive is newer than an ELF linked
from it (tie_objects()), or if the code sections of cm3_can.c.obj or can_ctrl.c.obj are not
those their compile command makes (model_chain_of()). It exits 1 if compile_commands.json has no
single command for one of those two objects or that compile fails. reported_build_ids are every
"build <id>" line the consoles printed: the bootloader's at every start, the node's, and each
payload's ("payload <kind>: build <id>").

    python bench/target.py                       # the final measurement (bench/README.md)
    python bench/target.py --runs 2 --seconds 30 --out /tmp/t
    python bench/target.py --quick --out /tmp/t
    python bench/target.py --replot
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shlex
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import isotp
from udsoncan.exceptions import (NegativeResponseException, TimeoutException,
                                 UnexpectedResponseException)

from fcn_tools import canbridge, canmirror, cm3node, decode, diag, elf, paths, plotstyle, qemu
from fcn_tools import results, runner, simctl, tester
from fcn_tools import flash as flash_format
from fcn_tools import flasher as flasher_tool
from fcn_tools import image as image_format
from fcn_tools.ports import PortAllocator

NAME = "target"
VERSION = 1

#: Exit status of a written result that holds a margin below 0 (bench/README.md).
EXIT_FINDINGS = 5

#: The defaults of the final measurement, and of --quick.
RUNS = 5
SECONDS = 60
QUICK_RUNS = 1
#: --quick's W1: past the tick wrap at 20 s (config/cm3/FreeRTOSConfig.h), and no longer.
QUICK_SECONDS = 22
#: The tick count wraps at this many seconds of guest time: W1 must run past it.
TICK_WRAP_S = 20
#: W2's trial runs until this alive line: the confirm comes after 5 s, and a whole round of
#: BMS_TaskStats (8 tasks x 200 ms) after it, so that method A has seen the confirm's path.
W2_ALIVE = 8
#: The confirmed start of W2 and node A after W3's rollback run until these alive lines.
W2_CONFIRMED_ALIVE = 2
W3_ALIVE = 4
#: How long a power-on may take to show what the bench waits for, beyond its guest seconds:
#: far above what it needs. Never a figure.
SLACK_S = 120.0

#: The margin keeps this much for an exception frame and the port's context save, which may not
#: have landed at the deepest point when the peak was read.
MARGIN_RESERVE = cm3node.STACK_TOLERANCE

#: The budgets, in bytes: the sizes of BOOT, RAM and a slot's payload in the memory map
#: (docs/target.md, The memory map).
BOOT_BUDGET = 64 * 1024
RAM_BUDGET = 128 * 1024 - 256
SLOT_PAYLOAD_BUDGET = 1024 * 1024 - 256
#: The SSRAM1 region the bootloader is loaded into.
BOOT_REGION_END = 0x10000
RAM_BASE = 0x20000000

#: The image versions, as the target tests use them.
NODE_A_VERSION = "1.0.0"
TRIAL_VERSION = "2.0.0"

#: W4's flasher, besides --slot-a/--slot-b: the link's waits (a UART carries the bus), and no
#: reset, so that node A is measured after the commit and before the reset (module text).
W4_FLASHER_OPTIONS = ("--slow-link", "--no-reset")
#: The data of a TransferData block: the node's maxNumberOfBlockLength, 1,026 (app/diag.h),
#: less the SID and the block counter. A whole download is the image's size in such blocks.
W4_BLOCK_DATA = 1024
#: What W4's two records ran, in each task's covered_by (the node's tasks run in both images).
W4_COVERED_BY = {"W4/A": "download, check, commit (image A)",
                 "W4/B": "ECUReset, trial start, UDS reads, routine confirm (image B)"}
#: W4/B's covered_by when the trial confirmed itself before the routine in a run (7F 31 22,
#: confirmed_by "node"), so that the routine's confirm path did not run in that run.
W4_B_CONFIRMED_BY_NODE = ("ECUReset, trial start, UDS reads, the trial's own confirm (image B; "
                          "the routine answered 7F 31 22 in run(s) {runs})")
#: W5's stimulus, armed behind the trial's first SYNC (canbridge.Bridge.arm_on_sync()): the
#: guest's controller model destroys the trial's first 32 transmissions, 8 each on the transmit
#: error counter, which takes it above 255: one bus-off (app/update.h, WHY 5 SECONDS).
W5_INJECT_COUNT = 32
W5_INJECT = f"can.inject tx {W5_INJECT_COUNT}"
#: What W5's record ran, in each task's covered_by.
W5_COVERED_BY = "bus-off and recovery in a trial (image B)"
#: The trial's line once its own window has confirmed it (app.c): W2's and W5's.
TRIAL_CONFIRMED = f"I app: confirmed: slot B, image {TRIAL_VERSION}, is the active image"
#: How long W5's client waits for one answer of the bridge's sim port: nothing else waits on the
#: link to the guest, no tester being on W5's bus (tests/target/test_bus_cm3.py's SIM_TIMEOUT_S).
SIM_TIMEOUT_S = 2.0
#: The node's line once cm3_can_start() has turned its receiver on (node_main_cm3.c).
NODE_STARTED = r"I main: scheduler starting"
#: The errors of W4/B's steps, which the bench's own tester makes, that a stall of the host can
#: cause: those a flasher step's error names in the words of tester.STALL_ERRORS (udsoncan's
#: timeout and unexpected response, can-isotp's blocking send that failed or did not end).
RESET_LEG_STALL_ERRORS = (TimeoutException, UnexpectedResponseException,
                          isotp.BlockingSendFailure, isotp.BlockingSendTimeout)
#: The bridge's counters that are host time (a harness diagnostic): not kept in the result.
BRIDGE_HOST_TIME = ("max_guest_silence_s",)
#: How often a wait of W4 looks again: it paces the wait, nothing else.
POLL_S = 0.2
TARGET = "mps2-an385"
LOOP_INSTRUCTIONS_NOTE = "subs and bne, 2 instructions per iteration (tests/cm3/payload, LOOP)"
#: Timer 0's count, in microseconds (25 MHz).
TIMER0_US_PER_COUNT = 0.04
#: A Cortex-M3 at 25 MHz, the AN385's clock, retires at most one instruction per cycle.
M3_INSTRUCTIONS_PER_US_AT_MOST = 25.0

#: The number of .bss symbols listed per program, largest first.
TOP_BSS = 12
#: The library whose objects the sizes give one by one, compiled and linked: lib/boot, whose
#: code size per object docs/update.md quotes.
OBJECT_LIBRARY = "libfcn_boot.a"

_BOOT_START = re.compile(r"^\[[ 0-9.]+\] I boot: fcn_boot \S+ starting: reset cause (\w+)",
                         re.MULTILINE)
_BUILD = re.compile(r"^\[[ 0-9.]+\] I (\w+): (?:payload \w+: )?build (\S+)$", re.MULTILINE)
_BOOT_PEAK = re.compile(r"I boot: stack peak (\d+) of (\d+) bytes")
_SELECT = re.compile(r"[IW] boot: select: (.*)$", re.MULTILINE)
_NODE_ENTRY = re.compile(r"I main: linked for slot (\w): vector table (0x[0-9a-f]+), entry VTOR "
                         r"(0x[0-9a-f]+)")
_NODE_CAUSE = re.compile(r"I main: reset cause (\w+)")
_HANDOFF = re.compile(r"I (?:main|payload): (?:payload \w+: )?hand-off slot (\w) (trial|confirmed) "
                      r"attempt (\d+), image ([0-9.]+), event (\w+)")
_PAYLOAD_ENTRY = re.compile(r"I payload: payload (\w+) \(linked for slot (\w)\): entry VTOR "
                            r"(0x[0-9a-f]+)")
_PAYLOAD_CAUSE = re.compile(r"I payload: payload \w+: hand-off .*; reset cause (\w+)")
_LOOP = re.compile(r"I payload: payload loop: (\d+) instructions in (\d+) counts of timer 0")
#: A node line at warning or error level, or a FATAL line.
_TROUBLE = re.compile(r"^(\[[ 0-9.]+\] [WE] .*|.*FATAL.*)$", re.MULTILINE)
#: lib/log's time stamp at the start of a line: a time of QEMU's, never kept in the result.
_STAMP = re.compile(r"^\[[ 0-9.]+\] ")


class Refused(RuntimeError):
    """A run that is not what the measurement needs: no result is written. `consoles` are the
    consoles of the run that failed, if it got that far (Bench.attempt() reads their starts)."""

    def __init__(self, message: str, consoles: list[str] | None = None):
        super().__init__(message)
        self.consoles = consoles


class HostStalled(Refused):
    """A W4 run that a stall of the host failed: its flasher in a step (tester.host_stall()), or
    one of the bench's W4/B steps (RESET_LEG_STALL_ERRORS with a pause of the guest's bytes it
    resumed from in StepWindow's window). The one Refused besides an unexpected WATCHDOG start
    that Bench.attempt() repeats."""


# ---------------------------------------------------------------------------------- binaries


@dataclass
class Programs:
    """What the bench runs: the checked binaries (name -> path, each carrying a build id), the
    raw payloads it packs (name -> path), and where they came from."""
    binaries: dict[str, Path]
    payloads: dict[str, Path]
    origin: str
    sha256: dict[str, str] = field(default_factory=dict)
    #: The link map of each program the sizes are taken from (name -> path).
    maps: dict[str, Path] = field(default_factory=dict)


def prepare_programs(build: bool, run=subprocess.run) -> Programs:
    """The bench's programs: the cm3 build's bootloader, node images and loop payload, with the
    link maps of the bootloader and the nodes, and the release build's fcn_flash; built first
    (scripts/build.sh cm3 release) unless `build` is False. FileNotFoundError if one is missing,
    a link map included: the sizes are part of the result, and a result without them is not
    written (exit status 1, as for a missing ELF), before anything is measured."""
    if build:
        print("building the cm3 and release presets (scripts/build.sh cm3 release) ...",
              flush=True)
        run(["bash", str(paths.REPO_ROOT / "scripts" / "build.sh"), "cm3", "release"],
            check=True)
        origin = "scripts/build.sh cm3 release"
    else:
        origin = "the cm3 and release builds as they were (--no-build)"
    binaries = {"fcn_boot_cm3": paths.cm3_boot_binary(),
                "fcn_node_cm3_a": paths.cm3_node("a", ".elf"),
                "fcn_node_cm3_b": paths.cm3_node("b", ".elf"),
                "payload_loop_a": paths.cm3_payload("loop", "a", ".elf"),
                "payload_fault_b": paths.cm3_payload("fault", "b", ".elf"),
                "fcn_flash": paths.flash_tool_binary()}
    # Every raw payload packed has its ELF among the binaries: check_payloads() ties each to it.
    payloads = {"fcn_node_cm3_a": paths.cm3_node("a"), "fcn_node_cm3_b": paths.cm3_node("b"),
                "payload_loop_a": paths.cm3_payload("loop", "a"),
                "payload_fault_b": paths.cm3_payload("fault", "b")}
    maps = {"fcn_boot_cm3": binaries["fcn_boot_cm3"].with_suffix(".map"),
            "fcn_node_cm3_a": paths.cm3_node("a", ".map"),
            "fcn_node_cm3_b": paths.cm3_node("b", ".map")}
    for path in (*binaries.values(), *payloads.values(), *maps.values()):
        if not path.exists():
            raise FileNotFoundError(f"{path} not found: build it with scripts/build.sh cm3 "
                                    "release (or run without --no-build)")
    return Programs(binaries, payloads, origin,
                    {name: results.sha256_of(path) for name, path in binaries.items()}, maps)


def loaded_bytes(image: elf.ElfFile) -> bytes:
    """What `objcopy -O binary` makes of `image`: the file bytes of its PT_LOAD segments at their
    load addresses, from the lowest, the gaps filled with 0."""
    loads = [segment for segment in image.loads() if segment.filesz]
    base = min(segment.paddr for segment in loads)
    out = bytearray(max(segment.paddr + segment.filesz for segment in loads) - base)
    for segment in loads:
        at = segment.paddr - base
        out[at:at + segment.filesz] = image.data[segment.offset:segment.offset + segment.filesz]
    return bytes(out)


def check_payloads(programs: Programs) -> None:
    """Each raw payload is the loaded bytes of the checked ELF of the same name: the image that
    runs is the one whose build id was checked. BuildIdMismatch otherwise (a stale .bin, or a
    payload with no checked ELF)."""
    for name, raw in programs.payloads.items():
        if name not in programs.binaries:
            raise results.BuildIdMismatch(f"{raw} has no ELF among the checked binaries: its "
                                          "build id cannot be checked")
        if raw.read_bytes() != loaded_bytes(elf.read(programs.binaries[name])):
            raise results.BuildIdMismatch(f"{raw} is not the loaded bytes of "
                                          f"{programs.binaries[name]}: build them again")


# ----------------------------------------------------------------------------- the consoles


@dataclass
class Start:
    """One start of the bootloader and what it started, from the console."""
    cause: str
    select: list[str]
    case: str
    boot_peak: int | None
    boot_stack: int | None
    image: dict | None
    fatal: list[str]
    trouble: list[str]


def _case(select: list[str]) -> str:
    text = " ".join(select)
    if "adopted the image" in text:
        return "factory adopt"
    if "rolled back" in text:
        return "rollback"
    if "as a trial" in text:
        return "trial"
    if "the confirmed image" in text:
        return "confirmed"
    return "nothing started"


def parse_starts(console: str) -> list[Start]:
    """The starts on a console, in their order (see Start)."""
    marks = list(_BOOT_START.finditer(console))
    starts = []
    for n, mark in enumerate(marks):
        part = console[mark.start():marks[n + 1].start() if n + 1 < len(marks) else len(console)]
        select = _SELECT.findall(part)
        peak = _BOOT_PEAK.search(part)
        image = None
        handoff = _HANDOFF.search(part)
        node = _NODE_ENTRY.search(part)
        payload = _PAYLOAD_ENTRY.search(part)
        if node or payload:
            image = {"program": "node" if node else f"payload {payload[1]}",
                     "linked_for_slot": node[1] if node else payload[2],
                     "vtor_at_entry": node[3] if node else payload[3],
                     "reset_cause": (_NODE_CAUSE.search(part) or _PAYLOAD_CAUSE.search(part)
                                     or [None, None])[1],
                     "handoff": None if handoff is None else {
                         "slot": handoff[1], "mode": handoff[2], "attempt": int(handoff[3]),
                         "image": handoff[4], "event": handoff[5]}}
        image_part = part[node.start():] if node else ""
        starts.append(Start(
            cause=mark[1], select=select, case=_case(select),
            boot_peak=int(peak[1]) if peak else None, boot_stack=int(peak[2]) if peak else None,
            image=image,
            fatal=[_STAMP.sub("", line) for line in part.splitlines() if "FATAL" in line],
            trouble=[_STAMP.sub("", line) for line in _TROUBLE.findall(image_part)]))
    return starts


def build_lines(console: str) -> list[tuple[str, str]]:
    """Every "build <id>" line of a console: (the tag that printed it, the id)."""
    return [(found[1], found[2]) for found in _BUILD.finditer(console)]


# ----------------------------------------------------------------------------- the board


class Bench:
    """The runs of one bench invocation: their work directories, the build ids the consoles
    reported, and the runs repeated after a watchdog reset that only the host's load explains."""

    def __init__(self, programs: Programs, workroot: Path):
        self.programs = programs
        self.root = workroot
        self.reported: dict[str, str] = {}
        self.repeated: list[dict] = []
        self.images = {name: elf.read(path) for name, path in programs.binaries.items()
                       if name.startswith("fcn_node_cm3_")}

    # ------------------------------------------------------------------------------ images

    def pack(self, payload: str, version: str) -> bytes:
        raw = self.programs.payloads[payload].read_bytes()
        return image_format.pack(raw, image_format.parse_version(version),
                                 image_format.TARGETS[TARGET])

    def flash_tool(self, flash: Path, command: str, image: bytes, name: str) -> dict:
        """`fcn_flash <command> --target mps2-an385` on `flash` with `image`: its JSON."""
        path = flash.parent / f"{name}.img"
        path.write_bytes(image)
        done = subprocess.run([str(self.programs.binaries["fcn_flash"]), command, "--flash-file",
                               str(flash), "--no-wait", "--target", TARGET, str(path)],
                              capture_output=True, text=True, timeout=60, check=False)
        if done.returncode != 0:
            raise Refused(f"fcn_flash {command}: {done.stdout}{done.stderr}")
        path.unlink()
        return json.loads(done.stdout)

    # ------------------------------------------------------------------------- power-ons

    def power_on(self, flash: Path, workdir: Path, until: str, timeout: float,
                 measure: str | None = None) -> tuple[str, dict | None]:
        """One power-on until the console holds `until`; if `measure` names a node image, the
        CPU is stopped and the node measured (measure_node()) before the power-off. The console
        and the measurement."""
        board = qemu.Board(self.programs.binaries["fcn_boot_cm3"], flash, workdir)
        board.start()
        measured = None
        try:
            result = board.wait_for(until, timeout)
            if result.ended == "matched" and measure is not None:
                board.stop()
                measured = measure_node(board, self.images[measure], workdir)
        finally:
            board.kill()
        console = board.uart0()
        if result.ended != "matched":
            raise Refused(f"/{until}/ never on the console ({result.ended}): see "
                          f"{workdir / 'uart0.log'}\n" + "\n".join(console.splitlines()[-30:]))
        if measured is not None:
            measured["mirror"] = mirror_of(workdir)
        return console, measured

    def record_builds(self, key: str, console: str) -> None:
        for n, (tag, found) in enumerate(build_lines(console), 1):
            self.reported[f"{key} build line {n} ({tag})"] = found

    def attempt(self, label: str, workdir: Path, causes: list[str], run):
        """`run(workdir)` once, or twice when the first attempt's only fault was a start after a
        WATCHDOG reset that the workload does not cause: QEMU runs without -icount, and a host
        stall of about 0.4 s lets the node's 500 ms watchdog expire with nothing wrong in the
        node (tests/target/test_node_cm3.py); or when a stall of the host failed W4's flasher or
        its W4/B steps (HostStalled). The repetition is recorded; a second such reset or stall,
        or any other unexpected start, refuses the run. `run` returns (consoles, value), or
        raises Refused with the consoles it got; `causes` are the expected reset causes of the
        starts of the consoles, in order."""
        for number in (1, 2):
            directory = workdir if number == 1 else workdir / "repeat"
            directory.mkdir(parents=True, exist_ok=True)
            try:
                consoles, value = run(directory)
            except Refused as error:
                consoles, value = error.consoles, error
            found = [] if consoles is None else [start.cause for console in consoles
                                                 for start in parse_starts(console)]
            if consoles is not None and found == causes and not isinstance(value, Refused):
                return consoles, value
            # A WATCHDOG start no workload causes, or a stall of W4's steps: once is the host's
            # load (see above).
            stalled = isinstance(value, HostStalled)
            if number == 1 and (stalled or ("WATCHDOG" in found and "WATCHDOG" not in causes)):
                why = (f"a W4 step failed by a stall of the host ({value})" if stalled else
                       "a start after a WATCHDOG reset that the workload does not cause (host "
                       "load? QEMU runs without -icount)")
                note = f"{label}: repeated once, {why}; its files are in {directory}"
                print(note, flush=True)
                self.repeated.append({"run": label, "starts": found, "files": str(directory)})
                continue
            if isinstance(value, Refused):
                raise Refused(f"{label}: {value}")
            raise Refused(f"{label}: bootloader starts {found}, expected {causes} (a WATCHDOG "
                          f"among them: host load?); see {directory}")
        raise AssertionError("unreachable")

    # -------------------------------------------------------------------------- workloads

    def w1(self, run: int, seconds: int) -> dict:
        """W1: node A adopted from lib/boot's factory state, `seconds` of guest time."""
        workdir = self.root / "W1" / f"run{run}"

        def once(directory: Path):
            flash = directory / "flash.bin"
            flash.write_bytes(flash_format.factory_state(
                {0: self.pack("fcn_node_cm3_a", NODE_A_VERSION)}))
            console, measured = self.power_on(flash, directory, rf"I app: alive: {seconds} s, ",
                                              seconds + SLACK_S, measure="fcn_node_cm3_a")
            flash.unlink()
            return [console], measured

        (console,), measured = self.attempt(f"W1 run {run}", workdir, ["POWER_ON"], once)
        self.record_builds(f"W1 run {run}", console)
        return {"run": run, "power_ons": [summarise_starts(console)], "node": measured}

    def w2(self, run: int) -> dict:
        """W2: node B staged behind node A confirms its trial; then a confirmed start."""
        workdir = self.root / "W2" / f"run{run}"

        def once(directory: Path):
            flash = directory / "flash.bin"
            self.flash_tool(flash, "factory", self.pack("fcn_node_cm3_a", NODE_A_VERSION), "a")
            self.flash_tool(flash, "stage", self.pack("fcn_node_cm3_b", TRIAL_VERSION), "b")
            trial, measured = self.power_on(
                flash, directory / "trial", rf"I app: alive: {W2_ALIVE} s, ", W2_ALIVE + SLACK_S,
                measure="fcn_node_cm3_b")
            if TRIAL_CONFIRMED not in trial:
                raise Refused(f"node B did not confirm itself: see {directory / 'trial'}")
            confirmed, _ = self.power_on(flash, directory / "confirmed",
                                         rf"I app: alive: {W2_CONFIRMED_ALIVE} s, ",
                                         W2_CONFIRMED_ALIVE + SLACK_S)
            flash.unlink()
            return [trial, confirmed], measured

        consoles, measured = self.attempt(f"W2 run {run}", workdir, ["POWER_ON", "POWER_ON"],
                                          once)
        for name, console in zip(("trial", "confirmed"), consoles):
            self.record_builds(f"W2 run {run} {name}", console)
        return {"run": run, "power_ons": [summarise_starts(console) for console in consoles],
                "node": measured}

    def w3(self, run: int) -> dict:
        """W3: the faulting payload staged behind node A, rolled back; node A runs."""
        workdir = self.root / "W3" / f"run{run}"

        def once(directory: Path):
            flash = directory / "flash.bin"
            self.flash_tool(flash, "factory", self.pack("fcn_node_cm3_a", NODE_A_VERSION), "a")
            self.flash_tool(flash, "stage", self.pack("payload_fault_b", TRIAL_VERSION), "b")
            console, measured = self.power_on(flash, directory, rf"I app: alive: {W3_ALIVE} s, ",
                                              W3_ALIVE + SLACK_S, measure="fcn_node_cm3_a")
            flash.unlink()
            return [console], measured

        (console,), measured = self.attempt(
            f"W3 run {run}", workdir, ["POWER_ON", "IMAGE_FAULT", "IMAGE_FAULT", "IMAGE_FAULT"],
            once)
        self.record_builds(f"W3 run {run}", console)
        return {"run": run, "power_ons": [summarise_starts(console)], "node": measured}

    def w4(self, run: int) -> tuple[dict, dict, dict]:
        """W4: node A updated over the bus to node B (module text). Its W4/A record (node A
        after the commit), its W4/B record (the confirmed trial) and its facts (w4.runs)."""
        workdir = self.root / "W4" / f"run{run}"

        def once(directory: Path):
            flash = directory / "flash.bin"
            self.flash_tool(flash, "factory", self.pack("fcn_node_cm3_a", NODE_A_VERSION), "a")
            images = {}
            for slot in ("A", "B"):
                images[slot] = directory / f"node_{slot.lower()}_{TRIAL_VERSION}.img"
                images[slot].write_bytes(self.pack(f"fcn_node_cm3_{slot.lower()}",
                                                   TRIAL_VERSION))
            console, value = self.update_over_the_bus(flash, directory, images)
            for path in (flash, *images.values()):
                path.unlink()
            return [console], value

        (console,), value = self.attempt(f"W4 run {run}", workdir, ["POWER_ON", "REQUESTED"],
                                         once)
        self.record_builds(f"W4 run {run}", console)
        starts = summarise_starts(console)
        # One power-on, two records: W4/B's start is the power-on's second (first_start, which
        # boot_records_of() numbers it by), and the record says who confirmed its trial
        # (stacks_of()'s covered_by).
        return ({"run": run, "power_ons": [starts[:1]], "node": value["a"]},
                {"run": run, "power_ons": [starts[1:]], "first_start": 2, "node": value["b"],
                 "confirmed_by": value["trial"]["confirmed_by"]},
                {"run": run, **{key: value[key]
                                for key in ("flasher", "trial", "reception", "bridge")}})

    def w5(self, run: int) -> tuple[dict, dict]:
        """W5: node B staged behind node A, its trial bus off from its first frames and
        recovered, confirmed by its own window (module text). Its record and its facts
        (w5.runs)."""
        workdir = self.root / "W5" / f"run{run}"

        def once(directory: Path):
            flash = directory / "flash.bin"
            self.flash_tool(flash, "factory", self.pack("fcn_node_cm3_a", NODE_A_VERSION), "a")
            self.flash_tool(flash, "stage", self.pack("fcn_node_cm3_b", TRIAL_VERSION), "b")
            console, value = self.trial_through_a_bus_off(flash, directory)
            flash.unlink()
            return [console], value

        (console,), value = self.attempt(f"W5 run {run}", workdir, ["POWER_ON"], once)
        self.record_builds(f"W5 run {run}", console)
        return ({"run": run, "power_ons": [summarise_starts(console)], "node": value["node"]},
                {"run": run, **{key: value[key]
                                for key in ("injection", "monitor", "can", "bridge")}})

    def update_over_the_bus(self, flash: Path, directory: Path,
                            images: dict[str, Path]) -> tuple[str, dict]:
        """One bridged power-on of W4 (bridged_power_on()): the console and what was measured.
        HostStalled if a stall of the host failed its flasher or its W4/B steps."""
        def finish(value: dict) -> None:
            # uart1.bin holds every byte of both starts. W4/B's mirror is node B's: the stream
            # from its start on.
            value["b"]["mirror"] = mirror_of(directory, start=2)

        return self.bridged_power_on(
            flash, directory,
            lambda board, bridge, spec, block: self._w4_legs(board, bridge, spec, directory,
                                                             images),
            finish)

    def trial_through_a_bus_off(self, flash: Path, directory: Path) -> tuple[str, dict]:
        """One bridged power-on of W5 (bridged_power_on()), the injection armed behind the
        first SYNC before QEMU starts, so that it cannot come after the trial's first frames:
        the console and what was measured."""
        def finish(value: dict) -> None:
            value["node"]["mirror"] = mirror_of(directory)

        return self.bridged_power_on(
            flash, directory,
            lambda board, bridge, spec, block: self._w5_trial(board, bridge, block, directory),
            finish, arm=[(1, W5_INJECT)], sim=True)

    def bridged_power_on(self, flash: Path, directory: Path, legs, finish, arm=(),
                         sim: bool = False) -> tuple[str, dict]:
        """One power-on with UART1 on a UDP CAN bus of its own (a block of fcn_tools.ports)
        through the bridge, which serves the block's sim port if `sim`, with `arm`'s (start,
        command) pairs armed before QEMU starts: legs(board, bridge, spec, block)'s value, then
        finish(value) once the bridge has closed (uart1.bin is whole then), with the bridge's
        counters added. The console and the value. Refused, with the console, if the run did
        not get what it needs."""
        block = PortAllocator().take()
        spec = f"udp:{block.bus}"
        board = None
        try:
            options = {"sim_port": block.sim} if sim else {}
            with canbridge.Bridge(spec, directory, **options) as bridge:
                for start, command in arm:
                    bridge.arm_on_sync(start, [command])
                board = qemu.Board(self.programs.binaries["fcn_boot_cm3"], flash, directory,
                                   uart1=bridge.chardev_args())
                board.start()
                try:
                    value = legs(board, bridge, spec, block)
                finally:
                    board.kill()
            finish(value)
            value["bridge"] = {name: count for name, count in bridge.counters().items()
                               if name not in BRIDGE_HOST_TIME}
            return board.uart0(), value
        except Refused as error:
            if error.consoles is None and board is not None:
                error.consoles = [board.uart0()]
            raise
        except Exception as error:  # noqa: BLE001 (udsoncan, isotp, the bus, the bridge, QMP)
            # Any failure of the run with the guest there: the console says whether a start
            # after a WATCHDOG reset caused it (attempt()), so it goes with the refusal.
            raise Refused(f"{type(error).__name__}: {error}; see {directory}",
                          None if board is None else [board.uart0()]) from error
        finally:
            block.release()

    def _w4_legs(self, board: qemu.Board, bridge: canbridge.Bridge, spec: str, directory: Path,
                 images: dict[str, Path]) -> dict:
        """W4's two measured legs on the running `board` (module text)."""
        _wait_synced(board, bridge, "node A", directory)

        # W4/A: the download, the check and the commit in node A; no reset.
        path = directory / "flash_report.json"
        started = time.monotonic()
        status, report, _ = tester.run_flasher(spec, None, path, *W4_FLASHER_OPTIONS,
                                               "--slot-a", str(images["A"]),
                                               "--slot-b", str(images["B"]))
        silences = tester.host_stall(status, report, started, time.monotonic(), bridge)
        if silences:
            raise HostStalled(f"step {report['failed_step']} failed while the guest's bytes "
                              f"paused and resumed {len(silences)} time(s); see {path}")
        flasher = flasher_facts(report)
        wrong = w4_not_exercised(flasher, None)
        if wrong:
            raise Refused(f"W4 did not exercise the paths it reports: {'; '.join(wrong)} (exit "
                          f"status {status}); see {path}")
        stats = TaskStatsReader(bridge.uart1_path)
        self._round_of_task_stats(stats, board, "node A after the commit", directory)
        board.stop()
        _wait_for_the_bridge(bridge)
        # Method A of node A from the stream as it was at the stop: the bytes of node B's start
        # come later in the same file.
        (directory / "W4A").mkdir(exist_ok=True)
        (directory / "W4A" / canbridge.UART1_FILE).write_bytes(bridge.uart1_path.read_bytes())
        node_a = measure_node(board, self.images["fcn_node_cm3_a"], directory)
        node_a["mirror"] = mirror_of(directory / "W4A")
        # The flasher has ended, so nothing more comes from the bus in this start: every frame
        # the bridge took from it since the SYNC has reached the guest's receive FIFO, unless
        # one was lost on the way (w4_not_exercised()).
        reception = {"W4/A": {
            "rx_delivered": rx_delivered(board, self.images["fcn_node_cm3_a"], directory),
            "frames_in_synced": bridge.counters()["frames_in_synced"]}}
        wrong = w4_not_exercised(flasher, None, reception)
        if wrong:
            raise Refused(f"W4 did not exercise the paths it reports: {'; '.join(wrong)}; see "
                          f"{directory}")
        at_stop = bridge.counters()["guest_bytes"]
        board.cont()
        # The bench's own stop is a pause of the guest's bytes that ends with the guest's first
        # write after the cont: W4/B's window opens only after that write has been read, so the
        # stop is never one of its steps' pauses (the bridge stamps a pause's end before it
        # counts the bytes that ended it).
        if not _wait_until(lambda: bridge.counters()["guest_bytes"] > at_stop
                           or not board.running(), SLACK_S) or not board.running():
            raise Refused(f"node A wrote nothing on UART1 after the CPU ran again; see "
                          f"{directory}")

        # W4/B: the reset into the trial, its UDS reads and its confirm, by the bench's own
        # tester. The stall rule of the flasher's run holds for these steps too: an error that
        # a stall gives, while the guest's bytes paused and resumed in the failed step or the
        # one before it (StepWindow), is HostStalled.
        window = StepWindow()
        try:
            trial, synced_before = self._reset_leg(bridge, spec, directory, window)
        except RESET_LEG_STALL_ERRORS as error:
            silences = bridge.guest_silences(window.begin(), time.monotonic(),
                                             tester.GUEST_SILENCE_S)
            if silences:
                raise HostStalled(f"W4/B failed in its step {window.failed()} "
                                  f"({type(error).__name__}: {error}) while the guest's bytes "
                                  f"paused and resumed {len(silences)} time(s); see "
                                  f"{directory}") from error
            raise
        wrong = w4_not_exercised(flasher, trial)
        if wrong:
            raise Refused(f"W4 did not exercise the paths it reports: {'; '.join(wrong)}; see "
                          f"{directory}")
        self._round_of_task_stats(stats, board, "the trial after its confirm", directory)
        board.stop()
        node_b = measure_node(board, self.images["fcn_node_cm3_b"], directory)
        reception["W4/B"] = {
            "rx_delivered": rx_delivered(board, self.images["fcn_node_cm3_b"], directory),
            "frames_in_synced": bridge.counters()["frames_in_synced"] - synced_before}
        wrong = w4_not_exercised(flasher, trial, reception)
        if wrong:
            raise Refused(f"W4 did not exercise the paths it reports: {'; '.join(wrong)}; see "
                          f"{directory}")
        return {"a": node_a, "b": node_b, "flasher": flasher, "trial": trial,
                "reception": reception}

    @staticmethod
    def _reset_leg(bridge: canbridge.Bridge, spec: str, directory: Path,
                   window: "StepWindow") -> tuple[dict, int]:
        """W4/B's steps on node A after the commit (module text): what the trial answered, and
        the bridge's frames_in_synced at the second SYNC (W4/B's frames from the bus are those
        after it). Each step is marked in `window` as it begins. The tester's session ends with
        the block, before the next stop."""
        with flasher_tool.connect(spec, slow_link=True) as client:
            window.step("ecu_reset")
            client.ecu_reset(1)
            if not _wait_until(lambda: bridge.counters()["starts"] >= 2
                               and bridge.counters()["syncs"] >= 2, SLACK_S):
                raise Refused(f"no SYNC of the node's start after the ECUReset; see {directory}")
            # The node's restart is a pause of its bytes that ended with its ONLINE, which the
            # SYNC answered: a pause the run expects, outside the window of the steps below.
            window.expected_pause_ended()
            synced_before = bridge.counters()["frames_in_synced"]
            window.step("wait_for_trial")
            boot = flasher_tool._wait_for_trial(  # the flasher's own poll and its drain
                client, "B", flasher_tool.TRIAL_WAIT_S,
                flasher_tool.SLOW_LINK_TRIAL_POLL_TIMEOUT_S)
            window.step("read_version")
            version = diag.read_version(client)
            window.step("extended_session")
            client.change_session(3)
            nrcs = {}
            try:
                window.step("confirm")
                client.start_routine(diag.RID_CONFIRM_TRIAL)
                confirmed_by = "routine"
            except NegativeResponseException as error:
                # conditionsNotCorrect: the trial confirmed itself first (its window ran in
                # guest time), as the flasher takes it; 22 FD 00 below says whether it did.
                if error.response.code != 0x22:
                    raise
                nrcs["confirm"] = error.response.code
                confirmed_by = "node"
            window.step("boot_info_after")
            after = diag.read_boot_info(client)
        return ({"boot_info_trial": boot.as_dict(), "version_read": version,
                 "confirmed_by": confirmed_by, "nrcs": nrcs, "boot_info_after": after.as_dict()},
                synced_before)

    def _w5_trial(self, board: qemu.Board, bridge: canbridge.Bridge, block,
                  directory: Path) -> dict:
        """W5's measured trial on the running `board` (module text): node B's measurement, the
        injection's answer, the update monitor and the controller's state and counts. Refused
        if the trial did not confirm or the run did not exercise what W5 reports."""
        _wait_synced(board, bridge, "node B", directory)
        stats = TaskStatsReader(bridge.uart1_path)
        image = self.images["fcn_node_cm3_b"]
        scratch = directory / "memsave.bin"
        if board.wait_for(re.escape(TRIAL_CONFIRMED), SLACK_S).ended != "matched":
            raise Refused(f"node B's trial did not confirm itself after the bus-off; see "
                          f"{directory}/uart0.log")
        # The flash task logs the confirm; the health task's monitor records it at its next
        # period. Its state is one byte, which a copy of the running guest cannot tear.
        if not _wait_until(lambda: not board.running() or cm3node.read_update_monitor(
                board, image, scratch)["state"] == "CONFIRMED", SLACK_S) or not board.running():
            raise Refused(f"node B's update monitor did not record the confirm; see {directory}")
        self._round_of_task_stats(stats, board, "the trial after its confirm", directory)
        # The controller's state and counts as the sim port gives them, the guest running (the
        # can.status of a host node), before the stop.
        with simctl.SimControl(block.sim, timeout=SIM_TIMEOUT_S) as sim:
            status = sim.can_status()
        board.stop()
        node = measure_node(board, image, directory)
        monitor = cm3node.read_update_monitor(board, image, scratch)
        can_stats = cm3node.read_can_stats(board, image, scratch)
        facts = {"injection": [{"start": record.start, "command": record.command,
                                "reply": record.reply, "error": record.error}
                               for record in bridge.at_sync()],
                 "monitor": {key: monitor[key] for key in W5_MONITOR},
                 "can": {**{key: status[key] for key in W5_CAN_STATUS},
                         "bus_off_events": can_stats["bus_off_events"]}}
        wrong = w5_not_exercised(facts)
        if wrong:
            raise Refused(f"W5 did not exercise the paths it reports: {'; '.join(wrong)}; see "
                          f"{directory}")
        return {"node": node, **facts}

    @staticmethod
    def _round_of_task_stats(stats: "TaskStatsReader", board: qemu.Board, what: str,
                             directory: Path) -> None:
        """Wait until every task has sent a BMS_TaskStats after those in the stream now: method
        A then holds what the tasks reached until now (W2_ALIVE's reasoning, as a count)."""
        mark = len(stats.tasks())
        if not _wait_until(lambda: set(stats.tasks()[mark:]) >= set(cm3node.TASK_STACKS)
                           or not board.running(), SLACK_S) or not board.running():
            raise Refused(f"{what}: not every task sent BMS_TaskStats; see {directory}")

    def loop(self, run: int) -> list[dict]:
        """The QEMU figure's payload, adopted from the factory state: its loops' counts."""
        workdir = self.root / "qemu" / f"run{run}"

        def once(directory: Path):
            flash = directory / "flash.bin"
            flash.write_bytes(flash_format.factory_state(
                {0: self.pack("payload_loop_a", NODE_A_VERSION)}))
            console, _ = self.power_on(flash, directory, r"payload loop: done", SLACK_S)
            flash.unlink()
            return [console], None

        (console,), _ = self.attempt(f"QEMU loop run {run}", workdir, ["POWER_ON"], once)
        self.record_builds(f"QEMU loop run {run}", console)
        return [{"instructions": int(found[1]), "timer0_counts": int(found[2])}
                for found in _LOOP.finditer(console)]


def summarise_starts(console: str) -> list[dict]:
    """The starts of one power-on as the result keeps them (no times)."""
    return [asdict(start) for start in parse_starts(console)]


def _wait_until(condition, timeout: float) -> bool:
    """Whether `condition()` came to hold within `timeout` seconds (a bound, never a figure)."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_S)
    return True


def _wait_synced(board: qemu.Board, bridge: canbridge.Bridge, node: str, directory: Path) -> None:
    """Wait until QEMU has connected UART1 to the bridge, `node` has started (its receiver on)
    and the bridge has synced it; Refused otherwise."""
    if not _wait_until(lambda: bridge.connected or not board.running(), SLACK_S) \
            or not bridge.connected:
        raise Refused(f"QEMU did not connect UART1 to the bridge; see {directory}/qemu.log")
    if board.wait_for(NODE_STARTED, SLACK_S).ended != "matched":
        raise Refused(f"{node} did not start; see {directory}/uart0.log")
    if not _wait_until(lambda: bridge.counters()["syncs"] >= 1, SLACK_S):
        raise Refused(f"the bridge wrote no SYNC; see {directory}")


def _wait_for_the_bridge(bridge: canbridge.Bridge, timeout: float = SLACK_S) -> None:
    """Wait, the CPU stopped, until the bridge has read what the guest wrote before the stop:
    its count of the guest's bytes stays the same over two polls."""
    last = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        now = bridge.counters()["guest_bytes"]
        if now == last:
            return
        last = now
        time.sleep(2 * POLL_S)
    raise Refused("the guest's bytes went on after the CPU was stopped")


class StepWindow:
    """The window of W4/B's steps in which a pause of the guest's bytes can explain a step's
    failure, as tester.host_stall()'s is for a flasher step: from the start of the step before
    the failed one (the last begun), whose late frames reach it, but never before the end of
    the last pause the run expects. Made once the guest has written again after the bench's
    stop of node A; expected_pause_ended() marks the next one, the node's restart at the
    ECUReset, when the bridge has synced the new start. So when the ECUReset step itself fails
    after the node did restart (its answer lost), the restart's pause is inside that step's
    window and the failure is taken as a stall: the run is repeated once, and a failure that
    is not the host's refuses the repeat as well. Times are time.monotonic(): host time, never
    a figure."""

    def __init__(self) -> None:
        self.floor = time.monotonic()
        self.steps: list[tuple[str, float]] = []

    def step(self, name: str) -> None:
        """Step `name` begins now."""
        self.steps.append((name, time.monotonic()))

    def expected_pause_ended(self) -> None:
        """A pause the run expects has ended: none before now is a stall of the later steps."""
        self.floor = time.monotonic()

    def failed(self) -> str | None:
        """The step that failed: the last one begun."""
        return self.steps[-1][0] if self.steps else None

    def begin(self) -> float:
        """Where the window of the failed step begins."""
        if not self.steps:
            return self.floor
        return max(self.floor, self.steps[max(len(self.steps) - 2, 0)][1])


class TaskStatsReader:
    """The task of every BMS_TaskStats in a node's UART1 stream (the bridge's uart1.bin), in the
    stream's order: each call decodes only the bytes the file gained since the call before
    (the file only grows while the bridge writes it), and only those frames."""

    def __init__(self, path: Path):
        self.path = path
        self.message = decode.load_database().get_message_by_name("BMS_TaskStats")
        self.names = list(cm3node.TASK_STACKS)
        self._decoder = canmirror.StreamDecoder(canmirror.NODE_TO_HOST)
        self._found: list[str] = []

    def tasks(self) -> list[str]:
        with self.path.open("rb") as stream:
            stream.seek(self._decoder.offset)
            data = stream.read()
        for item in self._decoder.feed(data):
            if isinstance(item, canmirror.BadPacket) or item.type != canmirror.FRAME_OUT:
                continue
            frame = item.value
            if frame.arbitration_id == self.message.frame_id \
                    and len(frame.data) == self.message.length:
                index = self.message.decode(bytes(frame.data), decode_choices=False,
                                            scaling=False)["TaskIndex"]
                if index < len(self.names):
                    self._found.append(self.names[index])
        return list(self._found)


def flasher_facts(report: dict) -> dict:
    """What W4 keeps of the flasher's report (it stays in the run's directory): its result, each
    step's outcome in order, the NRCs, the bytes and blocks of the download (the blocks it
    planned, and those the node answered: the count of the report's blocks_s, one per answered
    TransferData) and the image it chose. No time: the report's are the tester's clock with
    QEMU un-icounted."""
    steps = report.get("steps", [])
    image = report.get("image") or {}
    return {"result": report.get("result"), "failed_step": report.get("failed_step"),
            "steps_ok": {step["name"]: step["ok"] for step in steps},
            "nrcs": {step["name"]: step["nrc"] for step in steps if "nrc" in step},
            "bytes": image.get("size"), "blocks": report.get("blocks"),
            "blocks_answered": len(report.get("blocks_s", [])),
            "block_data": report.get("block_data"),
            "chosen_image": {"slot": report.get("slot"), "linked_slot": report.get("linked_slot"),
                             "file": Path(image["path"]).name if "path" in image else None,
                             "version": image.get("version"), "sha256": image.get("sha256")}}


def w4_not_exercised(flasher: dict, trial: dict | None, reception: dict | None = None) -> list[str]:
    """Why a W4 run did not exercise what its records cover (the module text, WHAT W4
    EXERCISED), none if it did: the flasher committed (its transfer and check steps ok), its
    check step ok, the blocks it planned the image's size in blocks of W4_BLOCK_DATA bytes (the
    node's block length) and every one of them answered; the trial read as TRIAL_VERSION and
    ended CONFIRMED in slot B, as the flasher's version_check and confirm_check require; per
    start in `reception` (W4/A, W4/B), the guest's rx_delivered at least the bridge's
    frames_in_synced of that start. `trial` None leaves the trial out (before the reset),
    `reception` None the starts."""
    wrong = []
    if flasher.get("result") != "committed":
        wrong.append(f"the flasher's result is {flasher.get('result')}, not committed (failed "
                     f"step {flasher.get('failed_step')})")
    size, blocks = flasher.get("bytes"), flasher.get("blocks")
    if not isinstance(size, int) or blocks != math.ceil(size / W4_BLOCK_DATA):
        wrong.append(f"{blocks} blocks for an image of {size} bytes, not one per "
                     f"{W4_BLOCK_DATA} bytes")
    if flasher.get("blocks_answered") != blocks:
        wrong.append(f"{flasher.get('blocks_answered')} of {blocks} blocks answered")
    if flasher.get("steps_ok", {}).get("check") is not True:
        wrong.append("the check step is not ok")
    if trial is not None:
        after = trial.get("boot_info_after") or {}
        if trial.get("version_read") != TRIAL_VERSION:
            wrong.append(f"the trial read as version {trial.get('version_read')}, not "
                         f"{TRIAL_VERSION}")
        if after.get("confirm_state") != "CONFIRMED":
            wrong.append(f"the trial ended {after.get('confirm_state')}, not CONFIRMED")
        if after.get("slot") != "B":
            wrong.append(f"the trial ended in slot {after.get('slot')}, not B")
    for start, counts in (reception or {}).items():
        delivered, synced = counts.get("rx_delivered"), counts.get("frames_in_synced")
        if not isinstance(delivered, int) or not isinstance(synced, int) or delivered < synced:
            wrong.append(f"{start}: the guest delivered {delivered} frames of the {synced} the "
                         f"bridge took from the bus")
    return wrong


#: What W5 keeps of the update monitor (update_monitor_t, app/update.h) and of can.status.
W5_MONITOR = ("state", "periods_needed", "bus_off_periods", "unacked_periods",
              "not_active_periods", "requested_period", "window_restarts")
W5_CAN_STATUS = ("bus_off", "state", "tec", "rec", "tx_failed")


def w5_not_exercised(facts: dict) -> list[str]:
    """Why a W5 run did not exercise what its record covers (the module text, WHAT W4 AND W5
    EXERCISED), none if it did: the bridge sent the armed injection behind the trial's first
    SYNC and the guest carried it out (its answer tx_errors=W5_INJECT_COUNT), the monitor
    counted at least one period with a bus-off, and the trial ended CONFIRMED."""
    wrong = []
    injected = [(record.get("start"), record.get("command"), record.get("reply"))
                for record in facts.get("injection") or []]
    if injected != [(1, W5_INJECT, {"tx_errors": str(W5_INJECT_COUNT)})]:
        wrong.append(f"the armed '{W5_INJECT}' was not carried out at the trial's start once: "
                     f"{facts.get('injection')}")
    monitor = facts.get("monitor") or {}
    periods = monitor.get("bus_off_periods")
    if not isinstance(periods, int) or periods < 1:
        wrong.append(f"bus_off_periods {periods}, not >= 1: no period of the trial saw the "
                     "bus-off")
    if monitor.get("state") != "CONFIRMED":
        wrong.append(f"the trial ended {monitor.get('state')}, not CONFIRMED")
    return wrong


def check_exercised(data: dict) -> None:
    """w4_not_exercised() of every W4 run and w5_not_exercised() of every W5 run of a result's
    data; Refused (exit status 1, no result) naming each run that did not exercise the paths it
    reports, or if there is no W4 or no W5 run."""
    w4_runs = data.get("w4", {}).get("runs", [])
    w5_runs = data.get("w5", {}).get("runs", [])
    wrong = [f"W4 run {run.get('run')}: {why}" for run in w4_runs
             for why in w4_not_exercised(run.get("flasher", {}), run.get("trial") or {},
                                         {start: (run.get("reception") or {}).get(start, {})
                                          for start in ("W4/A", "W4/B")})]
    wrong += [f"W5 run {run.get('run')}: {why}" for run in w5_runs
              for why in w5_not_exercised(run)]
    wrong += [f"no {name} run" for name, runs in (("W4", w4_runs), ("W5", w5_runs)) if not runs]
    if wrong:
        raise Refused(f"W4/W5 did not exercise the paths it reports: {'; '.join(wrong)}")


def rx_delivered(board: qemu.Board, image: elf.ElfFile, workdir: Path) -> int:
    """The frames the stopped guest put into its receive FIFO since its start (cm3_can's
    rx_delivered)."""
    return cm3node.read_can_stats(board, image, workdir / "memsave.bin")["rx_delivered"]


def measure_node(board: qemu.Board, image: elf.ElfFile, workdir: Path) -> dict:
    """Method B, the main stack and the node's counters, from the stopped guest."""
    scratch = workdir / "memsave.bin"
    stacks = cm3node.read_stacks(board, image, scratch)
    msp = cm3node.read_msp(board, image, scratch)
    counters = cm3node.read_counters(board, image, scratch)
    return {"stacks_b": {task: asdict(stack) for task, stack in stacks.items()},
            "msp": asdict(msp), "counters": asdict(counters)}


def start_offsets(data: bytes) -> list[int]:
    """Where each start of the node begins in its UART1 stream `data`: the block of the first
    ONLINE of each nonce other than the one before it, the bridge's rule for a new start
    (fcn_tools.canbridge, THE EPOCH)."""
    offsets, nonce = [], None
    for packet in canmirror.read(data).control:
        if packet.type == canmirror.ONLINE and packet.value.nonce != nonce:
            nonce = packet.value.nonce
            offsets.append(packet.offset)
    return offsets


def mirror_of(workdir: Path, start: int | None = None) -> dict:
    """Method A and the boot facts from the UART1 mirror of a node run in `workdir`: the whole
    stream, or with `start` (from 1) the stream from that start of the node on (start_offsets();
    W4/B's, after node A's frames in the same file). Refused if the stream has no such start."""
    path = workdir / "uart1.bin"
    if start is not None:
        data = path.read_bytes()
        offsets = start_offsets(data)
        if len(offsets) < start:
            raise Refused(f"{path}: {len(offsets)} starts of the node, no start {start}")
        path = workdir / f"start{start}" / canbridge.UART1_FILE
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data[offsets[start - 1]:])
    frames, mirror, unknown = cm3node.decode_mirror(path)
    boot_info = sorted({(frame.signals["BootMode"], frame.signals["BootEvent"],
                         frame.signals["BootEventSlot"], frame.raw["BootAttempt"])
                        for frame in frames if frame.name == "BMS_BootInfo"})
    node_info = sorted({(frame.signals["ActiveSlot"], frame.signals["ResetCause"])
                        for frame in frames if frame.name == "BMS_NodeInfo"})
    return {"stacks_a": cm3node.task_stats_peaks(frames), "frames": len(frames),
            "bad_blocks": len(mirror.bad), "unknown_frames": unknown,
            "boot_info": [dict(zip(("mode", "event", "event_slot", "attempt"), entry))
                          for entry in boot_info],
            "node_info": [dict(zip(("active_slot", "reset_cause"), entry))
                          for entry in node_info]}


# ------------------------------------------------------------------------------- the sizes


def tool_first_line(command: list[str]) -> str:
    done = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
    return done.stdout.splitlines()[0] if done.stdout else f"{command[0]}: no output"


def size_a(path: Path) -> dict[str, dict[str, int]]:
    """`arm-none-eabi-size -A` of an ELF: its allocated sections, {name: {size, addr}}."""
    done = subprocess.run(["arm-none-eabi-size", "-A", str(path)], capture_output=True,
                          text=True, timeout=60, check=True)
    image = elf.read(path)
    allocated = {section.name for section in image.sections if section.flags & elf.SHF_ALLOC}
    out = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) == 3 and parts[0] in allocated:
            out[parts[0]] = {"size": int(parts[1]), "addr": int(parts[2])}
    return out


_MAP_OUTPUT = re.compile(r"^(\.\S+)\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)")
_MAP_INPUT = re.compile(r"^ (\.\S+|COMMON)?\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)\s+(\S.*)$")
_MAP_NAME_ONLY = re.compile(r"^ (\.\S+|COMMON)\s*$")
_MAP_FILL = re.compile(r"^ \*fill\*\s+0x([0-9a-f]+)\s+0x([0-9a-f]+)")
_ALLOCATED_OUTPUT = (".vectors", ".text", ".ARM.exidx", ".data", ".bss", ".retained")
#: A mergeable input section (SHF_MERGE, -fdata-sections' .rodata.<name>.str1.1 and .cst<n>):
#: ld merges the strings and constants of all of them into one, so their sizes in the map are
#: those before merging, and none of them owns the bytes after merging alone.
_MERGEABLE = re.compile(r"\.(?:str\d+\.\d+|cst\d+)$")


def _library(origin: str) -> str:
    """The library an input section of a link map came from: an archive's file name, or for an
    object outside one the CMake target it was compiled for."""
    if "(" in origin:
        return Path(origin.split("(", 1)[0]).name
    parts = Path(origin).parts
    for part in parts:
        if part.endswith(".dir"):
            return part[:-len(".dir")] + " (objects)"
    return Path(origin).name


#: The kinds of bytes of a library's or an object's row (_kind()).
KINDS = ("text", "rodata", "data", "bss", "other")


def _kind(name: str, output: str) -> str:
    if name.startswith(".text"):
        return "text"
    if name.startswith(".rodata") or output == ".vectors":
        return "rodata"
    if name.startswith(".data"):
        return "data"
    if name.startswith(".bss") or name == "COMMON":
        return "bss"
    return "other"


def _member(origin: str) -> str | None:
    """The archive member an input section of a link map came from ("boot.c.obj" of
    "lib/boot/libfcn_boot.a(boot.c.obj)"), or None for an object outside an archive."""
    return origin.split("(", 1)[1].rstrip(")") if "(" in origin else None


def library_sizes(map_path: Path, objects_of: tuple[str, ...] = (OBJECT_LIBRARY,)) -> dict:
    """The bytes of the allocated output sections by where they came from, from GNU ld's map
    (after "Linker script and memory map"; the discarded input sections before it are not
    counted):
      libraries        per library, text (.text*), rodata (.rodata* and the vector table), data
                       (.data*) and bss (.bss* and COMMON), largest text first;
      objects          for each library of `objects_of` the map links from, the same per
                       object (archive member) it linked, by the same rules: its rows add up
                       to the library's row;
      merged           the mergeable strings and constants (see _MERGEABLE) of all libraries
                       together, after merging, and the count of input sections merged;
      fill             the alignment padding;
      output_sections  per output section, its size in the map and the bytes counted in it.
    An input section counts the bytes it occupies: up to the next input section's address (or
    the output section's end). A mergeable one is listed at its size before merging, at the
    address where the next input starts again; only the one that holds the merged contents
    occupies bytes. So the bytes counted in an output section never exceed its size, and the
    libraries' rodata leaves out their strings, which no library owns alone after merging."""
    lines = map_path.read_text(errors="replace").splitlines()
    start = lines.index("Linker script and memory map")
    outputs: dict[str, dict] = {}
    output = None
    pending = None
    for line in lines[start + 1:]:
        if line and not line[0].isspace():
            header = _MAP_OUTPUT.match(line)
            output = line.split()[0] if line.startswith(".") else None
            if output in _ALLOCATED_OUTPUT:
                if header is None:
                    raise ValueError(f"{map_path}: output section {output} without its address "
                                     "and size on its line")
                outputs[output] = {"addr": int(header[2], 16), "size": int(header[3], 16),
                                   "inputs": []}
            pending = None
            continue
        if output not in _ALLOCATED_OUTPUT:
            continue
        fill = _MAP_FILL.match(line)
        if fill:
            outputs[output]["inputs"].append((int(fill[1], 16), int(fill[2], 16), None, None))
            continue
        name_only = _MAP_NAME_ONLY.match(line)
        if name_only:
            pending = name_only[1]
            continue
        found = _MAP_INPUT.match(line)
        if not found:
            continue
        name = found[1] or pending
        pending = None
        if name is not None:
            outputs[output]["inputs"].append((int(found[2], 16), int(found[3], 16), name,
                                              found[4]))
    libraries: dict[str, dict[str, int]] = {}
    objects: dict[str, dict[str, dict[str, int]]] = {}
    merged = {"bytes": 0, "input_sections": 0}
    fill_bytes = 0
    counted_in: dict[str, dict[str, int]] = {}
    for output, section in outputs.items():
        inputs = section["inputs"]
        end = section["addr"] + section["size"]
        counted = 0
        for n, (addr, size, name, origin) in enumerate(inputs):
            bound = inputs[n + 1][0] if n + 1 < len(inputs) else end
            occupied = max(0, min(size, bound - addr)) if bound >= addr else size
            counted += occupied
            if name is None:
                fill_bytes += occupied
            elif _MERGEABLE.search(name):
                merged["bytes"] += occupied
                merged["input_sections"] += 1
            elif occupied:
                library = _library(origin)
                entry = libraries.setdefault(library, dict.fromkeys(KINDS, 0))
                entry[_kind(name, output)] += occupied
                if library in objects_of and _member(origin) is not None:
                    member = objects.setdefault(library, {}).setdefault(
                        _member(origin), dict.fromkeys(KINDS, 0))
                    member[_kind(name, output)] += occupied
        counted_in[output] = {"size": section["size"], "counted": counted}
    return {"libraries": dict(sorted(libraries.items(), key=lambda item: -item[1]["text"])),
            "objects": {library: dict(sorted(members.items()))
                        for library, members in objects.items()},
            "merged": {**merged, "note": "the mergeable strings and constants of all libraries "
                                         "together, after merging: ld lists each mergeable input "
                                         "at its size before merging, and no library owns the "
                                         "merged bytes alone"},
            "fill": fill_bytes, "output_sections": counted_in}


def check_link_map(name: str, link: dict, sections: dict[str, dict[str, int]]) -> None:
    """The map describes the ELF, and every byte is counted once: each output section it counts
    has the size `size -A` gives (a stale or a foreign .map differs), and the bytes counted in it
    (libraries, merged sections and fill) are exactly that size (more is an input section counted
    twice, less one not counted). Refused otherwise."""
    for output, entry in link["output_sections"].items():
        if entry["size"] == 0 and output not in sections:
            continue
        actual = sections.get(output, {}).get("size")
        if actual != entry["size"]:
            raise Refused(f"{name}'s link map gives {output} {entry['size']} bytes, size -A "
                          f"{actual}: the map is not this ELF's (build it again)")
        if entry["counted"] != entry["size"]:
            raise Refused(f"{name}'s link map: {entry['counted']} bytes counted in {output} of "
                          f"{entry['size']}: an input section counted twice or not at all")


_AR_MAGIC = b"!<arch>\n"
_AR_HEADER = 60


def archive_members(path: Path) -> dict[str, bytes]:
    """The members of a GNU ar archive (what CMake's ar makes of a static library), {name:
    bytes}, without the symbol table ("/") and the table of long names ("//"): a name of more
    than 15 characters is "/<offset>" into that table. ValueError for anything else, a thin
    archive or two members of one name included (which the per-object rows could not tell
    apart)."""
    data = path.read_bytes()
    if not data.startswith(_AR_MAGIC):
        raise ValueError(f"{path} is no ar archive (a thin archive holds no objects)")
    members: dict[str, bytes] = {}
    names = b""
    at = len(_AR_MAGIC)
    while at < len(data):
        header = data[at:at + _AR_HEADER]
        if len(header) < _AR_HEADER or header[58:60] != b"`\n":
            raise ValueError(f"{path}: a damaged member header at byte {at}")
        name = header[:16].decode("ascii").rstrip()
        size = int(header[48:58].decode("ascii"))
        body = data[at + _AR_HEADER:at + _AR_HEADER + size]
        at += _AR_HEADER + size + (size & 1)        # each member starts on an even byte
        if name in ("/", "/SYM64/"):
            continue
        if name == "//":
            names = body
            continue
        if name.startswith("/"):
            offset = int(name[1:])
            name = names[offset:names.index(b"/\n", offset)].decode("ascii")
        else:
            name = name.rstrip("/")
        if name in members:
            raise ValueError(f"{path} holds two members named {name}")
        members[name] = body
    return members


_MAP_MEMBER = re.compile(r"(\S+\.a)\(([^)\s]+)\)")


def linked_archive(maps: dict[str, Path], library: str = OBJECT_LIBRARY
                   ) -> tuple[str, dict[str, set[str]]]:
    """The archive `library` that the link maps link objects from, as they name it (a path
    relative to the build directory), and per program the members it linked. Refused if no map
    links from it, or if two maps name two different archives of that name."""
    archives: set[str] = set()
    linked: dict[str, set[str]] = {}
    for name, map_path in maps.items():
        text = map_path.read_text(errors="replace")
        memory_map = text[text.index("Linker script and memory map"):]
        for found in _MAP_MEMBER.finditer(memory_map):
            if Path(found[1]).name == library:
                archives.add(found[1])
                linked.setdefault(name, set()).add(found[2])
    if len(archives) != 1:
        raise Refused(f"the link maps link {library} from {sorted(archives) or 'nowhere'}: "
                      "one archive expected")
    return archives.pop(), linked


def tie_objects(maps: dict[str, Path], elfs: dict[str, Path], build_dir: Path,
                library: str = OBJECT_LIBRARY) -> tuple[Path, dict[str, Path]]:
    """The archive `library` that the link maps name (in `build_dir`, the cm3 build) and, per
    member, its object file of that build (in the archive's CMakeFiles/<target>.dir), tied to the
    programs the bench checked: each object file holds exactly the bytes of its member in the
    archive, and the archive is not newer than any ELF (`elfs`, name -> path) linked from it.
    So the compiled sizes are those of the objects in the links whose bytes the map counts.
    BuildIdMismatch (the bench's stale-build status) otherwise; FileNotFoundError for a file
    that is not there."""
    relative, linked = linked_archive(maps, library)
    archive = build_dir / relative
    if not archive.exists():
        raise FileNotFoundError(f"{archive} not found, which the link maps name: build it with "
                                "scripts/build.sh cm3")
    target = archive.stem.removeprefix("lib")
    directory = archive.parent / "CMakeFiles" / f"{target}.dir"
    try:
        members = archive_members(archive)
    except ValueError as error:
        raise Refused(str(error)) from error
    objects = {}
    for member, data in members.items():
        found = sorted(directory.rglob(member)) if directory.is_dir() else []
        if len(found) != 1:
            raise FileNotFoundError(f"{member} of {archive}: {len(found)} object files of that "
                                    f"name in {directory}, one expected: build it with "
                                    "scripts/build.sh cm3")
        if found[0].read_bytes() != data:
            raise results.BuildIdMismatch(
                f"{found[0]} is not the member {member} of {archive}, which the link maps name: "
                "its sizes would not be those of the objects linked; build them again "
                "(scripts/build.sh cm3)")
        objects[member] = found[0]
    stamp = archive.stat().st_mtime_ns
    newer_than = [f"{name} ({elfs[name]})" for name in sorted(linked)
                  if stamp > elfs[name].stat().st_mtime_ns]
    if newer_than:
        raise results.BuildIdMismatch(
            f"{archive} is newer than {', '.join(newer_than)}, linked from it: those were not "
            "linked from this archive; build them again (scripts/build.sh cm3)")
    return archive, objects


def compiled_sizes(objects: dict[str, Path]) -> dict[str, dict[str, int]]:
    """`arm-none-eabi-size` of each object file (name -> path): its text (code and read-only
    data, every function compiled), data and bss, as compiled, before the link."""
    done = subprocess.run(["arm-none-eabi-size", *map(str, objects.values())],
                          capture_output=True, text=True, timeout=60, check=True)
    by_path = {}
    for line in done.stdout.splitlines()[1:]:
        text, data, bss, _, _, filename = line.split(None, 5)
        by_path[filename] = {"text": int(text), "data": int(data), "bss": int(bss)}
    return {member: by_path[str(path)] for member, path in objects.items()}


def top_bss(image: elf.ElfFile, count: int = TOP_BSS) -> list[dict]:
    bss = image.section(".bss").index
    found = sorted((s for s in image.symbols if s.section_index == bss and s.size
                    and s.type == elf.STT_OBJECT), key=lambda s: (-s.size, s.name))
    return [{"symbol": s.name, "bytes": s.size} for s in found[:count]]


def ram_use(image: elf.ElfFile) -> dict:
    """RAM of a program: from the RAM's base to the end of .bss, and its main stack (between the
    linker's __stack_bottom and __stack_top), against RAM_BUDGET."""
    bss = image.section(".bss")
    stack = image.symbol("__stack_top").value - image.symbol("__stack_bottom").value
    used = (bss.addr + bss.size - RAM_BASE) + stack
    return {"data_and_bss_bytes": bss.addr + bss.size - RAM_BASE, "main_stack_bytes": stack,
            "used_bytes": used, "budget_bytes": RAM_BUDGET, "share": round(used / RAM_BUDGET, 4)}


def cm3_build_dir() -> Path:
    """The cm3 build's directory, which the link maps' paths are relative to."""
    return paths.build_root() / "cm3"


def check_objects(programs: Programs) -> tuple[Path, dict[str, Path]]:
    """tie_objects() for the programs of the bench: lib/boot's archive and object files of the
    cm3 build, tied to the ELFs the bench checked (BuildIdMismatch otherwise)."""
    return tie_objects(programs.maps, {name: programs.binaries[name] for name in programs.maps},
                       cm3_build_dir())


def objects_of(programs: Programs, links: dict[str, dict]) -> dict:
    """lib/boot's objects one by one (OBJECT_LIBRARY, every member of its archive by name):
    compiled, the text, data and bss of each object file (compiled_sizes()); and linked, per
    program, the bytes each takes in that program's link (library_sizes()'s objects, by its
    rules: the mergeable strings in the merged row, the fill in its own), which add up to the
    library's row of that program. The two differ: the link keeps only what the program
    reaches (--gc-sections drops the rest, -ffunction-sections and -fdata-sections give every
    function and object a section of its own) and puts the strings in the merged row."""
    archive, objects = check_objects(programs)
    linked = {}
    for name, link in links.items():
        rows = link["objects"].get(OBJECT_LIBRARY, {})
        strange = sorted(set(rows) - set(objects))
        if strange:
            raise Refused(f"{name}'s link map links {strange} from {OBJECT_LIBRARY}, which "
                          f"{archive} does not hold: the map is not of this build")
        linked[name] = {member: rows.get(member, dict.fromkeys(KINDS, 0))
                        for member in sorted(objects)}
    build = cm3_build_dir()
    return {"archive": archive.relative_to(build).as_posix(),
            "object_files": {member: path.relative_to(build).as_posix()
                             for member, path in sorted(objects.items())},
            "compiled": dict(sorted(compiled_sizes(objects).items())),
            "linked": linked,
            "note": OBJECTS_NOTE}


#: The programs whose sizes come with their link maps.
PROGRAMS_WITH_MAPS = ("fcn_boot_cm3", "fcn_node_cm3_a", "fcn_node_cm3_b")
#: The member of the sizes that gives lib/boot's objects one by one (objects_of()).
OBJECTS_MEMBER = "lib_boot_objects"
OBJECTS_NOTE = (
    "compiled: arm-none-eabi-size of each object file of the cm3 build (text is its code and "
    "read-only data, strings included, of every function compiled; data and bss), each file "
    "byte for byte its member of the archive the link maps name. linked: per program, the bytes "
    "each object takes in that link, from the link map, counted as the libraries are (text, "
    "rodata, data, bss; the mergeable strings are in merged_sections, the alignment fill in "
    "fill_bytes), so that they add up to the library's row. They differ: --gc-sections keeps "
    "only the sections a program reaches, and the strings are merged across the program.")


def sizes_of(programs: Programs) -> tuple[dict, dict]:
    """The sizes and the region use (see the module text). Every program's link map must be
    there (prepare_programs() checks it, and so does this, for a Programs made otherwise):
    FileNotFoundError before anything is measured, never a result without them."""
    boot_elf = programs.binaries["fcn_boot_cm3"]
    sizes = {}
    links = {}
    for name in PROGRAMS_WITH_MAPS:
        map_path = programs.maps.get(name)
        if map_path is None or not map_path.exists():
            raise FileNotFoundError(f"the link map of {name} ({map_path}) not found: build it "
                                    "with scripts/build.sh cm3")
    for name in PROGRAMS_WITH_MAPS:
        map_path = programs.maps[name]
        image = elf.read(programs.binaries[name])
        sections = size_a(programs.binaries[name])
        link = links[name] = library_sizes(map_path)
        check_link_map(name, link, sections)
        sizes[name] = {"size_a": sections, "libraries": link["libraries"],
                       "merged_sections": link["merged"], "fill_bytes": link["fill"],
                       "map_output_sections": link["output_sections"],
                       "top_bss": top_bss(image)}
    sizes[OBJECTS_MEMBER] = objects_of(programs, links)
    boot = elf.read(boot_elf)
    boot_bytes = sum(segment.filesz for segment in boot.loads()
                     if segment.filesz and segment.paddr < BOOT_REGION_END)
    regions = {
        "boot": {"used_bytes": boot_bytes, "budget_bytes": BOOT_BUDGET,
                 "share": round(boot_bytes / BOOT_BUDGET, 4)},
        "ram": {name: ram_use(elf.read(programs.binaries[name])) for name in PROGRAMS_WITH_MAPS},
        "slot": {name: {"used_bytes": programs.payloads[name].stat().st_size,
                        "budget_bytes": SLOT_PAYLOAD_BUDGET,
                        "share": round(programs.payloads[name].stat().st_size
                                       / SLOT_PAYLOAD_BUDGET, 4)}
                 for name in ("fcn_node_cm3_a", "fcn_node_cm3_b")},
    }
    return sizes, regions


# -------------------------------------------------------------------------------- analysis


def over_runs(values: list[int], workloads: list[str]) -> dict:
    """Per-run values (the n-th of workload workloads[n]) with their maximum and minimum over
    every run, and per workload its maximum, minimum and spread (max - min over its runs). The
    spread is never taken over two workloads: they run different paths, and their difference
    is not the repeatability of either."""
    by_workload: dict[str, list[int]] = {}
    for workload, value in zip(workloads, values, strict=True):
        by_workload.setdefault(workload, []).append(value)
    return {"per_run": values, "max": max(values), "min": min(values),
            "by_workload": {workload: {"max": max(found), "min": min(found),
                                       "spread": max(found) - min(found)}
                            for workload, found in by_workload.items()}}


def node_runs(workloads: dict) -> list[tuple[str, str, dict]]:
    """Every measured node run: (its workload, its label, its record)."""
    return [(name, f"{name} run {run['run']}", run) for name, workload in workloads.items()
            for run in workload["runs"] if run.get("node")]


#: The tasks whose deep paths need a bus with another node on it (docs/target.md, The CAN
#: controller model and its UART1 wire): in a run without a bridge the node is alone on lib/can's
#: modelled bus, receives nothing, and its confirm's CAN conditions are the model's verdict on a
#: bus nobody disturbs, so their peaks are those of the paths that ran, not of reception, the
#: diagnostics or a download over UDS. The marks of a result without W4's records (stacks_of()),
#: which the bench no longer writes (check_exercised()).
NO_BUS = "deep paths not exercised: no bus"
NOT_EXERCISED = {
    "can_rx": f"{NO_BUS} (no frame was received: the node is alone on its modelled bus)",
    "diag": f"{NO_BUS} (no diagnostic request was served: ISO-TP and UDS did not run)",
    "flash": f"{NO_BUS} (no download over UDS: the slot writer did not run; W2's confirm held "
             "its CAN conditions as the model's verdict on a lone node)",
}
#: The result's not_exercised with W4 and W5 (module text, WHAT W4 AND W5 EXERCISED).
EXERCISED_NOTE = (
    "W1 to W3 run without a bridge: the node is alone on lib/can's modelled bus and receives "
    "nothing in them. W4 updates node A over a UDP "
    "CAN bus that it is on through UART1 and the bridge, so reception, ISO-TP and UDS, the "
    "diagnostics, a download over UDS and the flash task's check and commit ran in node A "
    "(W4/A, measured before the reset), and the reset into the trial, its UDS reads and the "
    "routine confirm in node B (W4/B). In W5 the bridge has the guest's controller model "
    f"destroy the trial's first {W5_INJECT_COUNT} transmissions: the controller goes bus off, "
    "the transmit task takes it through the hold-off and the restart, and the trial confirms "
    "itself by its own window only after the periods the bus-off spoiled (w5.monitor). A result "
    "is written only when every W4 run committed the whole image with its check step ok, its "
    "trial ended CONFIRMED and each start's guest received every frame the bridge took from the "
    "bus for it, and every W5 run had the injection carried out, at least one period with a "
    "bus-off (bus_off_periods >= 1) and its trial CONFIRMED (otherwise exit status 1), so no "
    "task is marked as not exercised; each task's covered_by names W4's and W5's records. The "
    "controller model acknowledges the node's frames, as no peer on a UDP bus can, and nothing "
    "disturbs the bus in W2 or W4 (docs/target.md, The CAN controller model and its UART1 wire), "
    "so the trial's CAN conditions of the confirm (W2's and W4/B's) hold as the model's verdict "
    "on a bus nobody disturbs, and those confirms prove the supervision part only; W5's shows "
    "the bus-off condition evaluated.")
#: What the bus of these runs is not (the result's limits), in place of the "no bus" marks.
LIMITS = ["bus timing is the model's in QEMU real time, not a figure",
          "no bus load or flood on the target",
          "acknowledgement is modelled, as on the host"]


def stacks_of(workloads: dict) -> dict:
    """Per task: configured bytes, peaks by A and by B in each run (over every workload), their
    maximum, per workload their maximum and spread, B - A, whether the methods agree, the
    margin; with W4's and W5's records, what they covered (covered_by, W4_COVERED_BY and
    W5_COVERED_BY), and without W4's, for can_rx, diag and flash, what did not run
    (NOT_EXERCISED)."""
    runs = [(label, run) for _, label, run in node_runs(workloads)]
    names = [name for name, _, _ in node_runs(workloads)]
    # W4's records cover the deep paths of every task's image (a result is written only if
    # they ran: check_exercised()); without them the marks of NOT_EXERCISED stand. W5's adds a
    # bus-off and its recovery.
    covered = {name: what for name, what in {**W4_COVERED_BY, "W5": W5_COVERED_BY}.items()
               if name in names}
    # W4/B names the routine's confirm only if it ran in every W4/B run (confirmed_by).
    by_node = [run["run"] for run in workloads.get("W4/B", {}).get("runs", [])
               if run.get("confirmed_by") != "routine"]
    if "W4/B" in covered and by_node:
        covered["W4/B"] = W4_B_CONFIRMED_BY_NODE.format(runs=", ".join(map(str, by_node)))
    out = {}
    for task in cm3node.TASK_STACKS:
        configured = {run["node"]["stacks_b"][task]["configured"] for _, run in runs}
        if len(configured) != 1:
            raise Refused(f"{task}: configured bytes differ between runs: {configured}")
        a = [run["node"]["mirror"]["stacks_a"].get(task) for _, run in runs]
        if None in a:
            raise Refused(f"{task}: no BMS_TaskStats in the mirror of "
                          f"{[label for (label, _), x in zip(runs, a) if x is None]}")
        b = [run["node"]["stacks_b"][task]["peak"] for _, run in runs]
        size = configured.pop()
        peak = max(max(a), max(b))
        differences = [y - x for x, y in zip(a, b)]
        out[task] = {"configured_bytes": size, "runs": [label for label, _ in runs],
                     "peak_a_bytes": over_runs(a, names), "peak_b_bytes": over_runs(b, names),
                     "b_minus_a_bytes": {"per_run": differences, "min": min(differences),
                                         "max": max(differences)},
                     "a_and_b_agree": all(0 <= d <= cm3node.STACK_TOLERANCE
                                          for d in differences),
                     "max_peak_bytes": peak,
                     "margin_bytes": size - peak - MARGIN_RESERVE}
        if covered:
            out[task]["covered_by"] = dict(covered)
        if task in NOT_EXERCISED and not set(W4_COVERED_BY) <= set(covered):
            out[task]["not_exercised"] = NOT_EXERCISED[task]
    return out


def check_methods(stacks: dict) -> None:
    """Methods A and B agree in every run of every task, A <= B <= A + STACK_TOLERANCE (see the
    module text); Refused otherwise, naming each task and run that does not."""
    wrong = [f"{task} {label}: A {a}, B {b}"
             for task, entry in stacks.items()
             for label, a, b in zip(entry["runs"], entry["peak_a_bytes"]["per_run"],
                                    entry["peak_b_bytes"]["per_run"])
             if not 0 <= b - a <= cm3node.STACK_TOLERANCE]
    if wrong:
        raise Refused(f"methods A and B disagree (A <= B <= A + {cm3node.STACK_TOLERANCE} "
                      f"expected; one of them read the wrong stack): {'; '.join(wrong)}")


def msp_of(workloads: dict, model_chain: dict | None = None) -> dict:
    """The main stack over every node run; with `model_chain` (model_chain_of()), the static
    chain of the model's handlers next to the measured peaks."""
    runs = node_runs(workloads)
    names = [name for name, _, _ in runs]
    size = runs[0][2]["node"]["msp"]["size"]
    main = [run["node"]["msp"]["main_peak"] for _, _, run in runs]
    handler = [run["node"]["msp"]["handler_peak"] for _, _, run in runs]
    handlers = over_runs(handler, names)
    return {"size_bytes": size, "runs": [label for _, label, _ in runs],
            "main_before_scheduler_peak_bytes": over_runs(main, names),
            "handler_peak_bytes": handlers,
            # The handlers' peak per workload. W4 adds UART1's receive handler, the link's decoder
            # and the model's reception to the handlers that run in every workload (the model's
            # passes in IRQ 31 and timer 1, which also repeats ONLINE until a SYNC, UART0's and
            # UART1's transmit), so its peak can equal theirs: the figures need not differ, and a
            # rise over pre_m8_handler_peak (the peak an earlier tree had, cited, not measured
            # here) that W1 to W3 show too is the model's passes, not W4's receive path.
            "by_workload": {name: found["max"] for name, found in
                            handlers["by_workload"].items()},
            # What the simulator's own code needs of the main stack by the compiler's count, so
            # that its share of the peaks above is visible (model_chain_of()).
            **({"model_static_chain_bytes": model_chain} if model_chain is not None else {}),
            "pre_m8_handler_peak": PRE_M8_HANDLER_PEAK,
            "margin_bytes": size - max(max(main), max(handler)) - MARGIN_RESERVE}


#: The handlers' peak of the main stack before UART1 received anything (the product's handlers
#: only), cited from the result of an earlier tree: every run of its W1 to W3 had it.
PRE_M8_HANDLER_PEAK = {
    "bytes": 224,
    "source": "results/target.json of tree 10be65f3818cf4e47b71add97d961efeb72657fa (Phase 7, "
              "the CAN stand-in transmitting only): msp.handler_peak_bytes, W1 to W3"}

#: The objects of the controller model in the node, as the cm3 build's compile commands write
#: them (relative to its build directory): the driver's handlers and the model they run.
MODEL_OBJECTS = ("platform/cm3/CMakeFiles/fcn_cm3_node.dir/cm3_can.c.obj",
                 "lib/can/CMakeFiles/fcn_can.dir/can_ctrl.c.obj")
#: GCC's options that write each function's static stack (.su) and the call graph with it (.ci,
#: VCG) next to the object. They change no code, which model_chain_of() checks on the object.
STACK_USAGE_OPTIONS = ("-fstack-usage", "-fcallgraph-info=su")
#: sh_flags' SHF_EXECINSTR: a section of code.
SHF_EXECINSTR = 0x4
#: A function of a .ci file (its title: "file:name" for a static one, the name for an external
#: one), and a call. The label of a function compiled in the file ends in its stack: "\n<n>
#: bytes (<static|dynamic|dynamic,bounded>)", with "\n" written as two characters.
_CI_NODE = re.compile(r'node: \{ title: "([^"]+)" label: "([^"]*)"')
_CI_EDGE = re.compile(r'edge: \{ sourcename: "([^"]+)" targetname: "([^"]+)"')
_CI_STACK = re.compile(r"\\n(\d+) bytes \(([a-z,]+)\)$")
MODEL_CHAIN_NOTE = (
    "GCC's count, not a measurement: the cm3 build's own compile commands of the two objects, run "
    "again with -fstack-usage -fcallgraph-info=su into the bench's work directory (their code "
    "sections checked byte for byte against the build's objects, so the product is unchanged and "
    "the count is of its code). Per handler of cm3_can.c, the deepest chain of static frames "
    "through the functions of the two objects; a call out of them (calls_outside: the link's "
    "decoder, lib/ring, the time base, the driver's ISR through its pointer, lib/can's helpers) "
    "is not counted, nor the 32-byte frame the CPU stacks on entry. So a chain bounds what the "
    "two objects' own frames can take of the main stack on that handler's path, the simulator's "
    "share, but not the handler's whole need, and it is no figure of what ran: the paint's peaks "
    "are (handler_peak_bytes, by_workload).")


def static_chains(graphs: list[str]) -> dict:
    """The deepest static stack chain from each handler (a function named *_Handler) through the
    functions the call graphs `graphs` (GCC .ci texts) define: its bytes (the sum of the frames)
    and its functions; the most of them (max, entry); the functions called out of the graphs
    from what the handlers reach (calls_outside); the functions whose frame is not static.
    ValueError on recursion, which MISRA C forbids (rule 17.2) and a chain cannot bound."""
    frames, calls, outside = {}, {}, set()
    for text in graphs:
        for title, label in _CI_NODE.findall(text):
            found = _CI_STACK.search(label)
            if found:
                frames[title] = (label.split("\\n", 1)[0], int(found[1]), found[2])
        for source, target in _CI_EDGE.findall(text):
            calls.setdefault(source, []).append(target)
    deepest: dict[str, tuple[int, list[str]]] = {}
    reached: set[str] = set()

    def chain(title: str, path: tuple[str, ...]) -> tuple[int, list[str]]:
        if title in path:
            raise ValueError(f"recursion: {' -> '.join(frames[t][0] for t in (*path, title))}")
        if title not in deepest:
            reached.add(title)
            best = (0, [])
            for target in calls.get(title, []):
                if target in frames:
                    best = max(best, chain(target, (*path, title)), key=lambda found: found[0])
                else:
                    outside.add("indirect call" if target == "__indirect_call" else target)
            deepest[title] = (frames[title][1] + best[0], [frames[title][0], *best[1]])
        return deepest[title]

    by_entry = {}
    for title, (name, _, _) in sorted(frames.items()):
        if name.endswith("_Handler"):
            total, functions = chain(title, ())
            by_entry[name] = {"bytes": total, "chain": functions}
    if not by_entry:
        raise ValueError("no *_Handler in the call graphs")
    entry = max(by_entry, key=lambda name: by_entry[name]["bytes"])
    return {"max": by_entry[entry]["bytes"], "entry": entry, "by_entry": by_entry,
            "calls_outside": sorted(outside),
            "not_static": sorted(frames[t][0] for t in reached if frames[t][2] != "static")}


def _code_sections(path: Path) -> dict[str, bytes]:
    """The code sections of an object file, by name, with their bytes."""
    image = elf.read(path)
    return {section.name: image.data[section.offset:section.offset + section.size]
            for section in image.sections if section.flags & SHF_EXECINSTR}


def model_chain_of(build_dir: Path, workdir: Path, run=subprocess.run) -> dict:
    """msp.model_static_chain_bytes (MODEL_CHAIN_NOTE): MODEL_OBJECTS compiled again by the cm3
    build's commands (`build_dir`'s compile_commands.json) with STACK_USAGE_OPTIONS into
    `workdir`, never into the build. FileNotFoundError without a command or an object of the
    build; BuildIdMismatch if the code compiled is not the build's object's."""
    commands = json.loads((build_dir / "compile_commands.json").read_text())
    workdir.mkdir(parents=True, exist_ok=True)
    graphs = []
    for relative in MODEL_OBJECTS:
        found = []
        for entry in commands:
            argv = (shlex.split(entry["command"]) if "command" in entry
                    else list(entry["arguments"]))
            if "-o" in argv and argv[argv.index("-o") + 1] == relative:
                found.append((entry, argv))
        if len(found) != 1:
            raise FileNotFoundError(f"{len(found)} compile commands of {relative} in "
                                    f"{build_dir / 'compile_commands.json'}, one expected: build "
                                    "it with scripts/build.sh cm3")
        entry, argv = found[0]
        scratch = workdir / Path(relative).name
        argv[argv.index("-o") + 1] = str(scratch)
        run([argv[0], *STACK_USAGE_OPTIONS, *argv[1:]], cwd=entry["directory"], check=True,
            capture_output=True)
        product = build_dir / relative
        if _code_sections(scratch) != _code_sections(product):
            raise results.BuildIdMismatch(
                f"{product} is not the code its compile command makes: build it again "
                "(scripts/build.sh cm3)")
        graphs.append(scratch.with_suffix(".ci").read_text())
    try:
        chains = static_chains(graphs)
    except ValueError as error:
        raise Refused(f"the model's call graph: {error}") from error
    return {**chains, "objects": list(MODEL_OBJECTS), "note": MODEL_CHAIN_NOTE}


HEAP_NOTE = (
    "heap_4 sets its heap up at the first pvPortMalloc(); until then its counters read 0 (the "
    "*_read members keep what was read in every run). minimum_ever_free_bytes is heap_4's own "
    "minimum ever free, over the runs that set the heap up (set_up), and null when no run did: "
    "nothing was then ever allocated from the heap, and heap_4 has no minimum to report.")


def counters_of(workloads: dict) -> dict:
    runs = node_runs(workloads)
    names = [name for name, _, _ in runs]

    def values(key: str) -> list[int]:
        return [run["node"]["counters"][key] for _, _, run in runs]

    def spread_of(found: list[int]) -> dict:
        return over_runs(found, names)

    set_up = [bool(used) for used in values("heap_set_up")]
    # heap_4's own minimum, of the runs that set the heap up; of the others there is none.
    minimum = [(name, found) for name, found, used in
               zip(names, values("heap_minimum_ever_free"), set_up, strict=True) if used]
    return {"runs": [label for _, label, _ in runs],
            "heap": {"set_up": set_up, "set_up_in_runs": sum(set_up),
                     "heap_bytes": spread_of(values("heap_total")),
                     "free_bytes_read": spread_of(values("heap_free")),
                     "minimum_ever_free_bytes_read": spread_of(values("heap_minimum_ever_free")),
                     "minimum_ever_free_bytes": over_runs(
                         [found for _, found in minimum],
                         [name for name, _ in minimum]) if minimum else None,
                     "note": HEAP_NOTE},
            "log": {"lines": spread_of(values("log_lines")),
                    "dropped_lines": spread_of(values("log_dropped")),
                    "dropped_bytes": spread_of(values("log_dropped_bytes")),
                    "ring_peak_bytes": spread_of(values("log_ring_peak"))},
            "can": {"done": spread_of(values("can_done")),
                    "aborted": spread_of(values("can_aborted")),
                    "refused": spread_of(values("can_refused")),
                    "wire_tx_dropped": spread_of(values("can_wire_tx_dropped")),
                    "model_tx_frames": spread_of(values("can_model_tx_frames")),
                    "tx_attempts_failed": spread_of(values("can_tx_attempts_failed"))}}


def bootloader_of(workloads: dict) -> dict:
    """The bootloader's peak per case, over every start of that case (a W3 run has three trial
    starts), with per workload its maximum and spread."""
    cases: dict[str, tuple[list[int], list[str]]] = {}
    stack = None
    for name, workload in workloads.items():
        for run in workload["runs"]:
            for power_on in run["power_ons"]:
                for start in power_on:
                    if start["boot_peak"] is not None:
                        peaks, names = cases.setdefault(start["case"], ([], []))
                        peaks.append(start["boot_peak"])
                        names.append(name)
                        stack = start["boot_stack"]
    out = {}
    for case, (peaks, names) in sorted(cases.items()):
        found = over_runs(peaks, names)
        out[case] = {"peaks_bytes": peaks, "workloads": names, "max": found["max"],
                     "by_workload": found["by_workload"],
                     "margin_bytes": stack - found["max"] - MARGIN_RESERVE}
    return {"stack_bytes": stack, "cases": out}


def margins_below_zero(data: dict) -> list[dict]:
    """Every margin below 0 in `data`: a task's, the main stack's and the bootloader's in each
    case. Each is a finding: a stack too small for what the runs reached, kept in the result and
    given as the exit status."""
    found = [{"stack": f"task {task}", "margin_bytes": entry["margin_bytes"]}
             for task, entry in data["stacks"].items() if entry["margin_bytes"] < 0]
    if data["msp"]["margin_bytes"] < 0:
        found.append({"stack": "MSP", "margin_bytes": data["msp"]["margin_bytes"]})
    found += [{"stack": f"bootloader {case}", "margin_bytes": entry["margin_bytes"]}
              for case, entry in data["bootloader"]["cases"].items()
              if entry["margin_bytes"] < 0]
    return found


def boot_records_of(workloads: dict) -> list[dict]:
    records = []
    for name, workload in workloads.items():
        for run in workload["runs"]:
            for number, power_on in enumerate(run["power_ons"], 1):
                # A record that holds the later starts of a power-on (W4/B) numbers them from
                # its first_start, as they were within the power-on.
                first = run.get("first_start", 1) if number == 1 else 1
                for index, start in enumerate(power_on, first):
                    image = start["image"] or {}
                    handoff = image.get("handoff") or {}
                    records.append({"workload": name, "run": run["run"], "power_on": number,
                                    "start": index, "reset_cause": start["cause"],
                                    "case": start["case"], "select": start["select"],
                                    "program": image.get("program"),
                                    "slot": handoff.get("slot"), "mode": handoff.get("mode"),
                                    "attempt": handoff.get("attempt"),
                                    "image": handoff.get("image"), "event": handoff.get("event"),
                                    "image_reset_cause": image.get("reset_cause"),
                                    "vtor_at_entry": image.get("vtor_at_entry")})
    return records


def qemu_of(loops: list[dict]) -> dict:
    rates = [loop["instructions"] / (loop["timer0_counts"] * TIMER0_US_PER_COUNT)
             for loop in loops]
    rates_sorted = sorted(rates)
    median = rates_sorted[len(rates_sorted) // 2] if len(rates_sorted) % 2 else (
        rates_sorted[len(rates_sorted) // 2 - 1] + rates_sorted[len(rates_sorted) // 2]) / 2
    return {
        "note": "A figure of QEMU on this host, NOT of the node: how many guest instructions "
                "QEMU (without -icount) executed per microsecond of its virtual timer 0, which "
                "follows the host's clock. It is the measured reason why no time of the node "
                "on QEMU is a figure: a 25 MHz Cortex-M3 retires at most 25 instructions per "
                "microsecond.",
        "loop": LOOP_INSTRUCTIONS_NOTE, "timer0_us_per_count": TIMER0_US_PER_COUNT,
        "loops": loops,
        "instructions_per_virtual_us": results.distribution(rates, "instructions/µs",
                                                             decimals=1),
        "median_instructions_per_virtual_us": round(median, 1),
        "times_a_25_mhz_m3_at_most": round(median / M3_INSTRUCTIONS_PER_US_AT_MOST, 1)}


def check_runs(workloads: dict) -> None:
    """The functional checks of every run; Refused (no result) if one fails."""
    for _, label, run in node_runs(workloads):
        mirror = run["node"]["mirror"]
        if mirror["bad_blocks"] or mirror["unknown_frames"]:
            raise Refused(f"{label}: the mirror has {mirror['bad_blocks']} bad blocks and "
                          f"{mirror['unknown_frames']} frames not in the DBC")
    for name, workload in workloads.items():
        for run in workload["runs"]:
            for power_on in run["power_ons"]:
                for start in power_on:
                    if start["image"] and start["image"]["program"] == "node" and start["fatal"]:
                        raise Refused(f"{name} run {run['run']}: the node failed: "
                                      f"{start['fatal'][:3]}")
                    errors = [line for line in start["trouble"] if line.startswith("E ")]
                    if errors:
                        raise Refused(f"{name} run {run['run']}: error lines {errors[:3]}")


def measure(programs: Programs, args: argparse.Namespace) -> tuple[dict, dict[str, str]]:
    # The sizes first: a link map that is not its ELF's refuses the bench before any run.
    sizes, regions = sizes_of(programs)
    bench = Bench(programs, runner.bench_workdir(NAME))
    # The model's static chain from the build's own objects, before any run: an object that is
    # not its compile command's code refuses the bench as a stale build does.
    model_chain = model_chain_of(paths.build_root() / "cm3", bench.root / "stack_usage")
    workloads: dict = {"W1": {"description": f"power-on, factory adopt of node A, {args.seconds} "
                                             "s of guest time across the tick wrap",
                              "runs": []},
                       "W2": {"description": "node B staged behind node A, its trial confirmed "
                                             "(its CAN conditions the model's verdict: the node "
                                             "is alone on its modelled bus); then a confirmed "
                                             "start of node B", "runs": []},
                       "W3": {"description": "the faulting test payload staged behind node A, "
                                             "rolled back after 3 attempts; node A runs",
                              "runs": []},
                       "W4/A": {"description": "an update over the bus: node A, after the "
                                               "flasher's download, check and commit of node "
                                               f"{TRIAL_VERSION} into slot B, before the reset",
                                "runs": []},
                       "W4/B": {"description": "the same run after the ECUReset: the trial of "
                                               f"node {TRIAL_VERSION} in slot B after its UDS "
                                               "reads and its confirm", "runs": []},
                       "W5": {"description": "node B staged behind node A, its trial on a bus "
                                             "through the bridge, bus off from its first frames "
                                             f"({W5_INJECT}), recovered and confirmed by its own "
                                             "window", "runs": []}}
    w4_runs = []
    w5_runs = []
    loops = []
    for run in range(1, args.runs + 1):
        print(f"run {run} of {args.runs}: W1 ({args.seconds} s of guest time) ...", flush=True)
        workloads["W1"]["runs"].append(bench.w1(run, args.seconds))
        print(f"run {run} of {args.runs}: W2 ...", flush=True)
        workloads["W2"]["runs"].append(bench.w2(run))
        print(f"run {run} of {args.runs}: W3 ...", flush=True)
        workloads["W3"]["runs"].append(bench.w3(run))
        print(f"run {run} of {args.runs}: W4 (an update over the bus) ...", flush=True)
        record_a, record_b, facts = bench.w4(run)
        workloads["W4/A"]["runs"].append(record_a)
        workloads["W4/B"]["runs"].append(record_b)
        w4_runs.append(facts)
        print(f"run {run} of {args.runs}: W5 (a bus-off in a trial) ...", flush=True)
        record, facts = bench.w5(run)
        workloads["W5"]["runs"].append(record)
        w5_runs.append(facts)
        print(f"run {run} of {args.runs}: the QEMU loop ...", flush=True)
        loops.extend(bench.loop(run))
    check_runs(workloads)
    stacks = stacks_of(workloads)
    check_methods(stacks)
    data = {"workloads": workloads, "stacks": stacks, "not_exercised": EXERCISED_NOTE,
            "limits": LIMITS,
            "w4": {"note": "per W4 run: the flasher's report as kept (flasher_facts()), the "
                           "trial's boot information and who confirmed it, each start's "
                           "rx_delivered against the bridge's frames_in_synced (reception), the "
                           "bridge's counters (its host-time diagnostic left out; frames_out "
                           "counts the node's frames while the run lasts, so it depends on the "
                           "host's speed); the flasher's report "
                           "is in the run's directory", "runs": w4_runs},
            "w5": {"note": f"per W5 run: what the bridge sent behind the trial's first SYNC "
                           f"({W5_INJECT}) and the guest's answer (injection), the update "
                           "monitor at the stop (monitor: its periods are the health task's "
                           "periods of the trial, counted, never timed), the controller's "
                           "can.status on the bridge's sim port before the stop and the stopped "
                           "guest's count of bus-offs (can), and the bridge's counters (its "
                           "host-time diagnostic left out)", "runs": w5_runs},
            "msp": msp_of(workloads, model_chain),
            "counters": counters_of(workloads), "bootloader": bootloader_of(workloads),
            "boot_records": boot_records_of(workloads), "sizes": sizes, "regions": regions,
            "repeated": bench.repeated, "qemu": qemu_of(loops), "workdir": str(bench.root)}
    smallest = min(data["stacks"], key=lambda task: data["stacks"][task]["margin_bytes"])
    data["smallest_margin"] = {"task": smallest,
                               "margin_bytes": data["stacks"][smallest]["margin_bytes"],
                               "below_zero": [task for task, entry in data["stacks"].items()
                                              if entry["margin_bytes"] < 0]}
    data["margins_below_zero"] = margins_below_zero(data)
    return data, bench.reported


# -------------------------------------------------------------------------------- the summary


def summary_of(data: dict) -> dict:
    stacks = data["stacks"]
    smallest = min(stacks, key=lambda task: stacks[task]["margin_bytes"])
    counters = data["counters"]
    boot = data["bootloader"]
    regions = data["regions"]
    objects = data["sizes"][OBJECTS_MEMBER]
    summary = {
        "smallest_task_margin": {
            "bytes": results.figure(stacks[smallest]["margin_bytes"], "bytes"),
            # The task is named by its TaskIndex (fcn_tools.cm3node.TASK_STACKS' order).
            "task_index": results.figure(list(cm3node.TASK_STACKS).index(smallest), "index")},
        "task_margin": {task: results.figure(entry["margin_bytes"], "bytes")
                        for task, entry in stacks.items()},
        "task_peak_max": {task: results.figure(entry["max_peak_bytes"], "bytes")
                          for task, entry in stacks.items()},
        # Both ends: a B below A (min < 0) is as wrong as a B far above it (check_methods()).
        "method_b_minus_a_min": results.figure(
            min(entry["b_minus_a_bytes"]["min"] for entry in stacks.values()), "bytes"),
        "method_b_minus_a_max": results.figure(
            max(entry["b_minus_a_bytes"]["max"] for entry in stacks.values()), "bytes"),
        "msp_main_before_scheduler_peak": results.figure(
            data["msp"]["main_before_scheduler_peak_bytes"]["max"], "bytes"),
        "msp_handler_peak": results.figure(data["msp"]["handler_peak_bytes"]["max"], "bytes"),
        "msp_margin": results.figure(data["msp"]["margin_bytes"], "bytes"),
        "heap_set_up_in_runs": results.figure(counters["heap"]["set_up_in_runs"], "runs"),
        "log_dropped_lines": results.figure(counters["log"]["dropped_lines"]["max"], "lines"),
        "log_dropped_bytes": results.figure(counters["log"]["dropped_bytes"]["max"], "bytes"),
        "log_ring_peak": results.figure(counters["log"]["ring_peak_bytes"]["max"], "bytes"),
        "bootloader_peak": {case: results.figure(entry["max"], "bytes")
                            for case, entry in boot["cases"].items()},
        "boot_region_use": results.figure(regions["boot"]["used_bytes"], "bytes"),
        "ram_use": {name: results.figure(entry["used_bytes"], "bytes")
                    for name, entry in regions["ram"].items()},
        "slot_use": {name: results.figure(entry["used_bytes"], "bytes")
                     for name, entry in regions["slot"].items()},
        # lib/boot's objects as compiled (size's text: code and read-only data) and the .text
        # each takes in each program's link (sizes.lib_boot_objects says why they differ).
        "lib_boot_object_text_compiled": {
            member: results.figure(entry["text"], "bytes")
            for member, entry in objects["compiled"].items()},
        "lib_boot_object_text_linked": {
            program: {member: results.figure(entry["text"], "bytes")
                      for member, entry in members.items()}
            for program, members in objects["linked"].items()},
        # QEMU's own speed on this host, never a figure of the node (data's "qemu" says why).
        "qemu": {"guest_instructions_per_virtual_us": results.figure(
            data["qemu"]["median_instructions_per_virtual_us"], "instructions/µs (QEMU)")},
    }
    heap = counters["heap"]["minimum_ever_free_bytes"]
    if heap is not None:
        # heap_4's own reading, the smallest over the runs that set the heap up. A heap never
        # set up has no such figure, and none is put in its place (counters.heap.note).
        summary["heap_minimum_ever_free"] = results.figure(heap["min"], "bytes")
    return summary


def config_of(args: argparse.Namespace, programs: Programs) -> dict:
    cache = paths.build_root() / "cm3" / "CMakeCache.txt"
    flags = {}
    if cache.exists():
        for line in cache.read_text().splitlines():
            key, _, value = line.partition("=")
            name = key.split(":", 1)[0]
            if name in ("CMAKE_BUILD_TYPE", "CMAKE_C_FLAGS", "CMAKE_C_FLAGS_MINSIZEREL",
                        "CMAKE_EXE_LINKER_FLAGS"):
                flags[name] = value
    return {"runs": args.runs, "w1_guest_seconds": args.seconds, "w2_alive_s": W2_ALIVE,
            "w2_confirmed_alive_s": W2_CONFIRMED_ALIVE, "w3_alive_s": W3_ALIVE,
            "w4": {"flasher_options": [*W4_FLASHER_OPTIONS, "--slot-a", "--slot-b"],
                   "node_a_version": NODE_A_VERSION, "trial_version": TRIAL_VERSION,
                   "block_data_bytes": W4_BLOCK_DATA},
            "w5": {"armed_at_first_sync": W5_INJECT, "node_a_version": NODE_A_VERSION,
                   "trial_version": TRIAL_VERSION},
            "quick": args.quick, "binaries": programs.origin,
            "qemu": tool_first_line([qemu.QEMU, "--version"]), "machine": qemu.MACHINE,
            "icount": "off",
            "toolchain": tool_first_line(["arm-none-eabi-gcc", "--version"]),
            "preset": "cm3", "flags": flags, "c_library": "newlib-nano (--specs=nano.specs)",
            "margin_reserve_bytes": MARGIN_RESERVE,
            "budgets_bytes": {"boot": BOOT_BUDGET, "ram": RAM_BUDGET,
                              "slot_payload": SLOT_PAYLOAD_BUDGET},
            "payload_fault_b_sha256": results.sha256_of(programs.payloads["payload_fault_b"])}


#: What the result's note says first, in place of results.HOST_TIMING_NOTE, which is about the
#: FreeRTOS POSIX port and false here.
PREAMBLE = (
    "Measured on QEMU's model of a Cortex-M3 board (mps2-an385), not on a microcontroller: the "
    "bootloader and the node are the Cortex-M3 build's own programs, but QEMU executes them at "
    "the pace of the host, so their sizes, stack depths, counts and boot facts are the build's "
    "and their times are not.")
TIMING_NOTE = (
    "Here the node ran on QEMU's Cortex-M3 (mps2-an385), without -icount, as fast as the host "
    "let it: no figure in this file is a time, apart from the one under \"qemu\", which is "
    "QEMU's speed on this host and never a figure of the node. Stack peaks, sizes, counts and "
    "boot records are the Cortex-M3 build's own; what a run of fixed guest time holds (the "
    "frames, the log lines) depends on the host, and a high-water mark is the deepest point "
    "these runs reached, not a bound; in W1 to W3 the node is alone on its modelled bus and "
    "receives nothing, and the deep paths of can_rx, diag and flash run in W4's update over the "
    "bus, a bus-off and its recovery in W5's trial (see not_exercised and limits).")


# ------------------------------------------------------------------------------------ the plot


def plot(result: dict, path: Path) -> None:
    import matplotlib.pyplot as plt
    import numpy as np

    plotstyle.apply()
    fig, axes = plt.subplots(1, 2, figsize=(11.0, 4.8), gridspec_kw={"width_ratios": [3, 2]})
    fig.subplots_adjust(left=0.07, right=0.98, top=0.78, bottom=0.17, wspace=0.28)

    ax = axes[0]
    stacks = result["stacks"]
    names = list(stacks)
    x = np.arange(len(names))
    configured = [stacks[n]["configured_bytes"] for n in names]
    a = [stacks[n]["peak_a_bytes"]["max"] for n in names]
    b = [stacks[n]["peak_b_bytes"]["max"] for n in names]
    ax.bar(x, configured, 0.7, color=plotstyle.GRID, label="configured stack")
    ax.bar(x - 0.17, a, 0.32, color=plotstyle.SERIES[0],
           label="peak, method A (the node's own report), max over runs")
    ax.bar(x + 0.17, b, 0.32, color=plotstyle.SERIES[1],
           label="peak, method B (0xA5 paint scanned by the host), max over runs")
    # The margin is the gap from the higher peak up to this line, 64 B below the configured top.
    ax.hlines([c - MARGIN_RESERVE for c in configured], x - 0.35, x + 0.35,
              color=plotstyle.INK_MUTED, linewidth=0.9, linestyles=(0, (3, 2)),
              label=f"configured - {MARGIN_RESERVE} B reserve (the margin ends here)")
    for i, name in enumerate(names):
        ax.annotate(f"margin\n{stacks[name]['margin_bytes']} B", (x[i], configured[i]),
                    xytext=(0, 3), textcoords="offset points", ha="center", fontsize=6.5,
                    color=plotstyle.INK_SECONDARY)
    # A task whose deep paths did not run says so under its name (a result without W4).
    ax.set_xticks(x, [f"{n}\n(no bus)" if "not_exercised" in stacks[n] else n for n in names])
    ax.set_ylim(0, max(configured) * 1.14)  # room for the margins' labels
    ax.set_ylabel("bytes")
    ax.set_title("Task stacks on the Cortex-M3: peak against configured")
    plotstyle.legend_above(ax)

    ax = axes[1]
    regions = result["regions"]
    rows = [("BOOT: bootloader", regions["boot"]["used_bytes"], regions["boot"]["budget_bytes"])]
    rows += [(f"RAM: {name}", entry["used_bytes"], entry["budget_bytes"])
             for name, entry in regions["ram"].items()]
    rows += [(f"slot: {name}", entry["used_bytes"], entry["budget_bytes"])
             for name, entry in regions["slot"].items()]
    y = np.arange(len(rows))[::-1]
    shares = [used / budget * 100 for _, used, budget in rows]
    ax.barh(y, [100] * len(rows), 0.6, color=plotstyle.GRID, label="budget (100 %)")
    ax.barh(y, shares, 0.6, color=plotstyle.SERIES[2], label="used")
    for yy, (label, used, budget), share in zip(y, rows, shares):
        ax.annotate(f"{used:,} of {budget:,} B", (share, yy), xytext=(3, 0),
                    textcoords="offset points", va="center", fontsize=7,
                    color=plotstyle.INK_SECONDARY)
    ax.set_yticks(y, [label for label, _, _ in rows])
    ax.set_xlim(0, 115)
    ax.set_xlabel("share of the region's budget (%)")
    ax.grid(axis="x")
    ax.grid(axis="y", visible=False)
    ax.set_title("Memory regions against their budgets")
    plotstyle.legend_above(ax)

    plotstyle.footnote(fig, f"bench/target.py: QEMU mps2-an385 without -icount, "
                            f"{result['config']['runs']} run(s) of "
                            f"{', '.join(result['workloads'])}; bytes only, no times. "
                            f"Margin = configured - max peak - 64 B.")
    plotstyle.save(fig, path)


# -------------------------------------------------------------------------------------- main


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    results.add_bench_arguments(parser, quick=f"{QUICK_RUNS} run of each workload, W1 "
                                              f"{QUICK_SECONDS} s of guest time")
    parser.add_argument("--runs", type=int, default=None,
                        help=f"runs of each workload (default {RUNS})")
    parser.add_argument("--seconds", type=int, default=None,
                        help=f"W1's guest seconds (default {SECONDS}; more than {TICK_WRAP_S}, "
                             "the tick wrap)")
    for action in parser._actions:  # this bench's builds are the cm3 and the release preset's
        if "--no-build" in action.option_strings:
            action.help = ("do not run scripts/build.sh cm3 release first: measure the cm3 and "
                           "release builds as they are; the build ids are checked all the same")
    args = parser.parse_args(argv)
    args.runs = args.runs or (QUICK_RUNS if args.quick else RUNS)
    args.seconds = args.seconds or (QUICK_SECONDS if args.quick else SECONDS)
    if args.runs < 1 or args.seconds <= TICK_WRAP_S:
        parser.error(f"--runs must be at least 1 and --seconds above {TICK_WRAP_S}")
    return args


def main(argv: list[str] | None = None) -> int:
    started = time.monotonic()
    args = parse_args(argv)
    out = results.output_dir(args)
    if args.replot:
        path = out / f"{NAME}.json"
        if not path.exists():
            print(f"nothing to replot: {path} does not exist", file=sys.stderr)
            return 1
        plot(json.loads(path.read_text()), path.with_suffix(".png"))
        print(f"redrew {path.with_suffix('.png')}")
        return 0
    if not qemu.available():
        print(f"no result written: {qemu.QEMU} not found", file=sys.stderr)
        return 1
    try:
        load = results.check_load(args.max_load, args.allow_loaded)
        programs = prepare_programs(build=not args.no_build)
        results.require_tree_build(programs.binaries)
        check_payloads(programs)
        check_objects(programs)
        data, reported = measure(programs, args)
        check_exercised(data)
        path = results.write_result(NAME, data, summary_of(data), config_of(args, programs), out,
                                    version=VERSION, preamble=PREAMBLE, timing_note=TIMING_NOTE,
                                    load=load,
                                    binaries=programs.binaries, reported_build_ids=reported,
                                    binary_sha256=programs.sha256)
    except results.HostLoaded as error:
        print(error, file=sys.stderr)
        return results.EXIT_HOST_LOADED
    except results.BuildIdMismatch as error:
        print(f"no result written: {error}", file=sys.stderr)
        return results.EXIT_BUILD_MISMATCH
    except KeyboardInterrupt as error:
        return runner.interrupted_status(error)
    except (Refused, cm3node.NodeImageError, qemu.QmpError, FileNotFoundError,
            subprocess.CalledProcessError) as error:
        print(f"no result written: {error}", file=sys.stderr)
        return 1
    plot(json.loads(path.read_text()), path.with_suffix(".png"))
    for task, entry in data["stacks"].items():
        # The spread is run to run within a workload, never across two (over_runs()).
        by_workload = ", ".join(
            f"{name} {found['max']}/{entry['peak_b_bytes']['by_workload'][name]['max']} "
            f"spread {found['spread']}/{entry['peak_b_bytes']['by_workload'][name]['spread']}"
            for name, found in entry["peak_a_bytes"]["by_workload"].items())
        print(f"{task:8s} configured {entry['configured_bytes']} B, peak A max "
              f"{entry['peak_a_bytes']['max']}, B max {entry['peak_b_bytes']['max']}, B - A "
              f"{entry['b_minus_a_bytes']['min']}..{entry['b_minus_a_bytes']['max']}, margin "
              f"{entry['margin_bytes']} B; A/B per workload: {by_workload}"
              + (f" [{entry['not_exercised']}]" if "not_exercised" in entry else ""))
    msp = data["msp"]
    print(f"MSP      {msp['size_bytes']} B: main before the scheduler "
          f"{msp['main_before_scheduler_peak_bytes']['max']}, handlers "
          f"{msp['handler_peak_bytes']['max']}, margin {msp['margin_bytes']} B")
    for case, entry in data["bootloader"]["cases"].items():
        print(f"boot     {case}: peak {entry['max']} of {data['bootloader']['stack_bytes']} B, "
              f"margin {entry['margin_bytes']} B")
    for run in data["w5"]["runs"]:
        monitor, can_state = run["monitor"], run["can"]
        print(f"W5 run {run['run']}: bus_off_periods {monitor['bus_off_periods']}, "
              f"unacked_periods {monitor['unacked_periods']}, window_restarts "
              f"{monitor['window_restarts']}, requested_period {monitor['requested_period']} "
              f"(periods_needed {monitor['periods_needed']}); can bus_off {can_state['bus_off']}, "
              f"state {can_state['state']}")
    print(f"qemu     {data['qemu']['median_instructions_per_virtual_us']} guest instructions per "
          "virtual µs (QEMU on this host, not the node)")
    print(f"wrote {path} and {path.with_suffix('.png')}")
    # The bench's own run time, for the README's table of durations: printed, never written.
    print(f"bench run time {time.monotonic() - started:.0f} s (host)")
    below = data["margins_below_zero"]
    if below:
        # A finding: the result keeps it, and the status says so (bench/README.md).
        print("FINDING: margin below 0 for "
              + ", ".join(f"{found['stack']} ({found['margin_bytes']} B)" for found in below),
              file=sys.stderr)
        return EXIT_FINDINGS
    return 0


if __name__ == "__main__":
    sys.exit(main())
