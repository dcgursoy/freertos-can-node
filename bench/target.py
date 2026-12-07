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
      node A runs until "alive: W3_ALIVE s", then is measured.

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
                    handlers' peak since, from the paint of the copied main stack;
  counters          the log ring's lines, drops and peak, the CAN controller's counts and heap_4's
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
wrong thing, and no result is written. can_rx, diag and flash are marked "deep paths not
exercised: no bus" (NOT_EXERCISED).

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
from it (tie_objects()). reported_build_ids are every
"build <id>" line the consoles printed: the bootloader's at every start, the node's, and each
payload's ("payload <kind>: build <id>").

    python bench/target.py                       # the final measurement, about 10 minutes
    python bench/target.py --runs 2 --seconds 30 --out /tmp/t
    python bench/target.py --quick --out /tmp/t
    python bench/target.py --replot
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from fcn_tools import cm3node, elf, paths, plotstyle, qemu, results, runner
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format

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
    """A run that is not what the measurement needs: no result is written."""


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
        node (tests/target/test_node_cm3.py). The repetition is recorded; a second such reset,
        or any other unexpected start, refuses the run. `run` returns (consoles, value);
        `causes` are the expected reset causes of the starts of the consoles, in order."""
        for number in (1, 2):
            directory = workdir if number == 1 else workdir / "repeat"
            directory.mkdir(parents=True, exist_ok=True)
            try:
                consoles, value = run(directory)
            except Refused as error:
                consoles, value = None, error
            found = [] if consoles is None else [start.cause for console in consoles
                                                 for start in parse_starts(console)]
            if consoles is not None and found == causes:
                return consoles, value
            # A WATCHDOG start no workload causes: once is the host's load (see above).
            if number == 1 and "WATCHDOG" in found and "WATCHDOG" not in causes:
                note = (f"{label}: repeated once, a start after a WATCHDOG reset that the "
                        f"workload does not cause (host load? QEMU runs without -icount); its "
                        f"files are in {directory}")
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
            if f"I app: confirmed: slot B, image {TRIAL_VERSION}, is the active image" \
                    not in trial:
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


def measure_node(board: qemu.Board, image: elf.ElfFile, workdir: Path) -> dict:
    """Method B, the main stack and the node's counters, from the stopped guest."""
    scratch = workdir / "memsave.bin"
    stacks = cm3node.read_stacks(board, image, scratch)
    msp = cm3node.read_msp(board, image, scratch)
    counters = cm3node.read_counters(board, image, scratch)
    return {"stacks_b": {task: asdict(stack) for task, stack in stacks.items()},
            "msp": asdict(msp), "counters": asdict(counters)}


def mirror_of(workdir: Path) -> dict:
    """Method A and the boot facts from the UART1 mirror of a node run in `workdir`."""
    frames, mirror, unknown = cm3node.decode_mirror(workdir / "uart1.bin")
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
#: controller model and its UART1 wire): the node is alone on lib/can's modelled bus, receives
#: nothing, and its confirm's CAN conditions are the model's verdict on a bus nobody disturbs, so
#: their peaks are those of the paths that ran, not of reception, the diagnostics or a download
#: over UDS.
NO_BUS = "deep paths not exercised: no bus"
NOT_EXERCISED = {
    "can_rx": f"{NO_BUS} (no frame was received: the node is alone on its modelled bus)",
    "diag": f"{NO_BUS} (no diagnostic request was served: ISO-TP and UDS did not run)",
    "flash": f"{NO_BUS} (no download over UDS: the slot writer did not run; W2's confirm held "
             "its CAN conditions as the model's verdict on a lone node)",
}
NOT_EXERCISED_NOTE = (
    "The node is alone on lib/can's modelled bus (docs/target.md, The CAN controller model and "
    "its UART1 wire): it receives nothing, and the model acknowledges its frames as it does for "
    "a lone node, so the trial's CAN conditions of the confirm hold on a bus nobody disturbs and "
    "W2's confirm proves the supervision part only. Reception, ISO-TP and UDS, the diagnostics, "
    "a download over UDS and the flash task's slot writer did not run: the peaks of can_rx, diag "
    "and flash are those of the paths that ran, not those tasks' needs (each is marked in "
    "stacks).")


def stacks_of(workloads: dict) -> dict:
    """Per task: configured bytes, peaks by A and by B in each run (over every workload), their
    maximum, per workload their maximum and spread, B - A, whether the methods agree, the
    margin, and for can_rx, diag and flash what did not run (NOT_EXERCISED)."""
    runs = [(label, run) for _, label, run in node_runs(workloads)]
    names = [name for name, _, _ in node_runs(workloads)]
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
        if task in NOT_EXERCISED:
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


def msp_of(workloads: dict) -> dict:
    runs = node_runs(workloads)
    names = [name for name, _, _ in runs]
    size = runs[0][2]["node"]["msp"]["size"]
    main = [run["node"]["msp"]["main_peak"] for _, _, run in runs]
    handler = [run["node"]["msp"]["handler_peak"] for _, _, run in runs]
    return {"size_bytes": size, "runs": [label for _, label, _ in runs],
            "main_before_scheduler_peak_bytes": over_runs(main, names),
            "handler_peak_bytes": over_runs(handler, names),
            "margin_bytes": size - max(max(main), max(handler)) - MARGIN_RESERVE}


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
                for index, start in enumerate(power_on, 1):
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
    workloads: dict = {"W1": {"description": f"power-on, factory adopt of node A, {args.seconds} "
                                             "s of guest time across the tick wrap",
                              "runs": []},
                       "W2": {"description": "node B staged behind node A, its trial confirmed "
                                             "(its CAN conditions the model's verdict: the node "
                                             "is alone on its modelled bus); then a confirmed "
                                             "start of node B", "runs": []},
                       "W3": {"description": "the faulting test payload staged behind node A, "
                                             "rolled back after 3 attempts; node A runs",
                              "runs": []}}
    loops = []
    for run in range(1, args.runs + 1):
        print(f"run {run} of {args.runs}: W1 ({args.seconds} s of guest time) ...", flush=True)
        workloads["W1"]["runs"].append(bench.w1(run, args.seconds))
        print(f"run {run} of {args.runs}: W2 ...", flush=True)
        workloads["W2"]["runs"].append(bench.w2(run))
        print(f"run {run} of {args.runs}: W3 ...", flush=True)
        workloads["W3"]["runs"].append(bench.w3(run))
        print(f"run {run} of {args.runs}: the QEMU loop ...", flush=True)
        loops.extend(bench.loop(run))
    check_runs(workloads)
    stacks = stacks_of(workloads)
    check_methods(stacks)
    data = {"workloads": workloads, "stacks": stacks, "not_exercised": NOT_EXERCISED_NOTE,
            "msp": msp_of(workloads),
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
    "these runs reached, not a bound; the node is alone on its modelled bus and receives "
    "nothing, so the deep paths of can_rx, diag and flash did not run (see not_exercised).")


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
    # The tasks whose deep paths need a bus say so under their name (NOT_EXERCISED).
    ax.set_xticks(x, [f"{n}\n(no bus)" if n in NOT_EXERCISED else n for n in names])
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
                            f"{result['config']['runs']} run(s) of W1-W3; bytes only, no times. "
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
              + (f" [{NO_BUS}]" if task in NOT_EXERCISED else ""))
    msp = data["msp"]
    print(f"MSP      {msp['size_bytes']} B: main before the scheduler "
          f"{msp['main_before_scheduler_peak_bytes']['max']}, handlers "
          f"{msp['handler_peak_bytes']['max']}, margin {msp['margin_bytes']} B")
    for case, entry in data["bootloader"]["cases"].items():
        print(f"boot     {case}: peak {entry['max']} of {data['bootloader']['stack_bytes']} B, "
              f"margin {entry['margin_bytes']} B")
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
