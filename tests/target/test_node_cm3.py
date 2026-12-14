# SPDX-License-Identifier: MIT
"""The node scenarios of the Cortex-M3 build (docs/target.md, How the target tests run): the node
itself (platform/cm3/node_main_cm3.c, linked for slot A and for slot B) started by the bootloader
on QEMU's mps2-an385.

The AN385 has no CAN controller: the node's frames go to lib/can's controller model, run in the
guest's interrupts (platform/cm3/cm3_can.c), which paces them at 500 kbit/s and acknowledges them
as for a node alone on its bus, and mirrors every frame it sent to UART1; the harness puts UART1
into run<N>/uart1.bin. fcn_tools.canmirror reads the file back into frames, which the DBC
decoder and its E2E check (fcn_tools.decode) take as frames from the bus. So the telemetry is
judged as the system tests judge it on the host, offline.

  - Node A in lib/boot's factory state, adopted by the bootloader, runs 40 s of guest time,
    across the tick wrap at 20 s (config/cm3/FreeRTOSConfig.h: configINITIAL_TICK_COUNT), then
    the CPU is stopped over QMP and every task's stack, the counters of the transmit queue's
    slots and the CAN controller's counts (UART1 is a file here, no bridge, so the link received
    nothing) are copied out (QMP memsave) before the power-off. One run, shared by the tests of its
    part (a module fixture). It is the longest run here, and so the one most exposed to a host
    stall (see below): it is repeated once, and the repetition recorded, when its only fault is
    a start after a WATCHDOG reset it does not cause.
  - Node B staged by the flash tool behind node A confirms itself after its 5 s window; after a
    power-off the next start is node B, confirmed.
  - The test payload that faults, staged behind node A, is rolled back after its three
    attempts, and node A reports the hand-off ROLLBACK.

STACKS. Method A is the node's own report, BMS_TaskStats: the kernel's high-water mark of each
task, taken by plat_stack_task() (cm3_stack.c; the figure plat_stack_report() gives) and read here
from the last frame of each task in uart1.bin. Method B is the host's: each task's stack
is found in the node ELF's symbol table, copied out of the stopped guest and scanned for the
kernel's 0xA5 paint. B is read after A's last frame of each task (up to one round of TaskStats,
8 x 200 ms, later), and a high-water mark only grows, so A <= B; they must agree within
STACK_TOLERANCE.

QEMU runs without -icount: every time here is the host's, and nothing is a figure. The tests
assert outcomes. A WATCHDOG reset a scenario does not cause fails with a "host load?" hint
(conftest.py). The guest's clock runs on while QEMU's CPU thread is held up (a stalled write of
a UART file, the host not scheduling it, both suspected, neither shown), so a stall of about
0.4 s lets the node's 500 ms watchdog expire with nothing wrong in the node; it has been seen on
a quiet host, with the PC in the UART1 drain or in the idle task. Node A's run is therefore
repeated once when that is its only fault, as fcn_tools.timing repeats a run that missed only
host timing: the first attempt's files stay in node_a/attempt1/, the repetition is a warning in
pytest's summary and is written to node_a/repeated.txt, and a second such reset fails. A
WATCHDOG reset that comes with anything else wrong fails at once. Node B's power-ons run seconds
of guest time too (its 5 s window, then until it has been alive 2 s), and so does the faulting
trial's (until node A has been alive 2 s after the rollback): each is repeated once by the same
rule, from the flash file as it was before it (conftest.py, power_on(repeat=True)). The faulting
trial names its three IMAGE_FAULT starts and their "FATAL UsageFault" lines, which then do not
rule the repetition out; a fourth, node A's own, still does. The UART0 and UART1 files of every
run stay in the artifacts directory (test_node_cm3/ and the scenarios' own directories), which
CI uploads.
"""
from __future__ import annotations

import os
import re
import struct
import warnings
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from fcn_tools import canmirror, cm3node, e2e, elf, qemu
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format
from fcn_tools.decode import DecodedFrame, Decoder

pytestmark = [pytest.mark.target, pytest.mark.timeout(600)]

SLOT_A, SLOT_B = 0, 1
#: The guest seconds node A runs: the tick wraps at 20 s, so 40 s cross it with as much after
#: the wrap as before it.
RUN_SECONDS = 40
#: How long a run may take to show what a test waits for: far above what it needs (node A's
#: 40 s of guest time run at about the host's pace); never a figure.
RUN_TIMEOUT_S = RUN_SECONDS + 120.0
#: The node's line once a second (app.c, the health task).
ALIVE = r"I app: alive: {} s, "

#: The tasks in the order of BMS_TaskStats' TaskIndex (app.c, s_stats_tasks), each with the
#: symbol of its stack in the node ELF. The idle task's stack is the kernel's own
#: (configKERNEL_PROVIDED_STATIC_MEMORY): a static inside a function of tasks.c, which GCC
#: names with a suffix, so it is found by its prefix.
#: (Shared with bench/target.py: fcn_tools.cm3node.)
TASK_STACKS = cm3node.TASK_STACKS
#: Methods A and B may differ by this much (B >= A, see STACKS): what the task can push after
#: A's last frame without reaching deeper code than before, an exception frame and the context
#: the port saves (bench/target.py keeps the same 64 B out of its margin). Measured: 0.
STACK_TOLERANCE = cm3node.STACK_TOLERANCE
#: The cyclic slots of the transmit queue whose counters are read (app.c: SLOT_HEARTBEAT and the
#: others), by message: the heartbeat and every message protected with E2E.
SLOTS = {"BMS_Heartbeat": 0, "BMS_PackStatus": 1, "BMS_CellVoltages1": 2, "BMS_CellVoltages2": 3,
         "BMS_Temperatures": 4, "BMS_Fault": 7}
E2E_MESSAGES = ("BMS_PackStatus", "BMS_CellVoltages1", "BMS_CellVoltages2", "BMS_Temperatures",
                "BMS_Fault")
#: At most this many values of a message replaced before they went out in a 40 s run: the node
#: replaces one only when the transmit task has not run for a whole period, which a loaded host
#: can cause (QEMU runs without -icount), most often while the guest starts.
MAX_SUPERSEDED = 5
#: E2E Profile 11's counter runs 0 to 14; the receiver starts as if it had last seen 14
#: (fcn_tools.e2e: the initial state 0xE), so it expects 0 first.
E2E_COUNTER_MODULO = 15
E2E_COUNTER_BEFORE_FIRST = 14

_BOOT_START = re.compile(r"I boot: fcn_boot \S+ starting: reset cause (\w+)")
_NODE_START = re.compile(r"I main: fcn_node \S+ starting")
#: A line at warning or error level, or a FATAL line (lib/log's format, cm3_hooks.c).
_TROUBLE = re.compile(r"^(\[[ 0-9.]+\] [WE] .*|.*FATAL.*|.*assert.*)$", re.MULTILINE)


def _required() -> bool:
    return os.environ.get("FCN_REQUIRE_TARGET", "0") == "1"


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _check_starts(console: str, path: Path, causes: list[str]) -> None:
    """The bootloader started once per entry of `causes`, with those reset causes: no reset the
    scenario does not cause. A WATCHDOG among them that `causes` does not list is the host's
    load more likely than the node (conftest.py)."""
    found = _BOOT_START.findall(console)
    if "WATCHDOG" in found and "WATCHDOG" not in causes:
        pytest.fail(f"a start after a WATCHDOG reset that this scenario does not cause (host "
                    f"load? QEMU runs without -icount): see {path}\n{_tail(console)}",
                    pytrace=False)
    assert found == causes, f"bootloader starts {found}, expected {causes}; see {path}"


def decode(path: Path) -> tuple[list[DecodedFrame], canmirror.Mirror]:
    """The frames of the UART1 mirror file `path`, decoded and E2E-checked in their order; and
    the mirror (its bad blocks, its tail)."""
    mirror = canmirror.read_file(path)
    decoder = Decoder()
    frames = [decoder.decode(message) for message in mirror.frames]
    unknown = [message for message, frame in zip(mirror.frames, frames) if frame is None]
    assert not unknown, f"{len(unknown)} frames not in the DBC, the first {unknown[0]}"
    return [frame for frame in frames if frame is not None], mirror


def named(frames: list[DecodedFrame], name: str) -> list[DecodedFrame]:
    found = [frame for frame in frames if frame.name == name]
    assert found, f"no {name} in the mirror"
    return found


#: The build id the ELF at a path carries (platform/common/build_id.h: fcn_build_id).
build_id = cm3node.elf_build_id


# ----------------------------------------------------------------------- node A, 40 s, adopted


#: A task's stack as method B reads it (fcn_tools.cm3node).
StackB = cm3node.StackB


@dataclass
class SlotCounts:
    """A cyclic slot's counters of the transmit queue (lib/can/can_txq.h, can_txq_slot_stats_t),
    read from the stopped guest."""
    produced: int
    sent: int
    superseded: int
    pending: int


@dataclass
class NodeRun:
    console: str
    path: Path
    frames: list[DecodedFrame]
    mirror: canmirror.Mirror
    slots: dict[str, SlotCounts]
    stacks: dict[str, StackB] = field(default_factory=dict)
    #: cm3_can.c's counts in the stopped guest (fcn_tools.cm3node.read_can_stats).
    can_stats: dict[str, int] = field(default_factory=dict)


def slot_counts(board: qemu.Board, image: elf.ElfFile, slot: int, path: Path) -> SlotCounts:
    """The counters of the transmit queue's cyclic `slot`, copied out of the guest: the queue is
    app/can_io.c's s_queue, and node_main_cm3.c's fcn_txq_layout says where in it they lie.

    Read a stopped guest to have all four counters consistent with each other. A running guest is
    read too (test_bus_cm3.heartbeats_produced), but only for `produced`: a single counter that
    only the transmit queue writes, whose low word cannot wrap during a test, so the copy cannot
    catch it half written."""
    stats, size, produced, sent, superseded, pending = struct.unpack(
        "<6I", image.symbol_bytes("fcn_txq_layout"))
    queue = _stack_symbol(image, "s_queue")
    data = board.memsave(queue.value + stats + slot * size, size, path)
    path.unlink()

    def u64(offset: int) -> int:
        return struct.unpack_from("<Q", data, offset)[0]

    return SlotCounts(u64(produced), u64(sent), u64(superseded),
                      struct.unpack_from("<I", data, pending)[0])


def _stack_symbol(image: elf.ElfFile, name: str) -> elf.Symbol:
    try:
        return cm3node.stack_symbol(image, name)
    except cm3node.NodeImageError as error:
        raise AssertionError(str(error)) from None


#: The figures of a stack's bytes at an address (fcn_tools.cm3node).
method_b = cm3node.method_b


def _run_node_a(target_build, work: Path, image: elf.ElfFile):
    """One run of node A in `work` (see node_a()): the run's result, its console, the slots'
    counters, the stacks and the CAN controller's counts (all three empty unless the run got to
    RUN_SECONDS)."""
    flash = work / "flash.bin"
    packed = _pack(target_build["node_a"].read_bytes())
    flash.write_bytes(flash_format.factory_state({SLOT_A: packed}))
    board = qemu.Board(target_build["boot"], flash, work)
    board.start()
    stacks = {}
    slots = {}
    can_stats = {}
    try:
        result = board.wait_for(ALIVE.format(RUN_SECONDS), RUN_TIMEOUT_S)
        if result.ended == "matched":
            board.stop()
            can_stats = cm3node.read_can_stats(board, image, work / "can_stats.bin")
            for name, slot in SLOTS.items():
                slots[name] = slot_counts(board, image, slot, work / "slot.bin")
            for task, name in TASK_STACKS.items():
                symbol = _stack_symbol(image, name)
                data = board.memsave(symbol.value, symbol.size, work / f"stack_{task}.bin")
                stacks[task] = method_b(data, symbol.value)
                (work / f"stack_{task}.bin").unlink()
    finally:
        board.kill()
    flash.unlink()
    return result, board.uart0(), slots, stacks, can_stats


def _only_an_unexpected_watchdog(console: str) -> bool:
    """Whether node A's run went wrong only by a start after a WATCHDOG reset, which node A's
    scenario never causes: every start but the first is one, nothing but the watchdog's own
    FATAL line reports a failure, and no reason other than WATCHDOG was recorded."""
    starts = _BOOT_START.findall(console)
    fatal = [line for line in console.splitlines() if "FATAL" in line]
    return (len(starts) >= 2 and starts[0] == "POWER_ON"
            and all(cause == "WATCHDOG" for cause in starts[1:])
            and all(line.startswith("FATAL watchdog") for line in fatal))


@pytest.fixture(scope="module")
def node_a(target_build, artifacts_root) -> NodeRun:
    """Node A, adopted from lib/boot's factory state, run RUN_SECONDS of guest time; the CPU
    stopped, the slots' counters and the stacks copied out (method B), then the power-off. Run
    once more, recorded, if the first run's only fault was a WATCHDOG start (module text)."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if _required():
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    work = artifacts_root / "test_node_cm3" / "node_a"
    work.mkdir(parents=True, exist_ok=True)
    image = elf.read(target_build["node_a.elf"])

    result, console, slots, stacks, can_stats = _run_node_a(target_build, work, image)
    if _only_an_unexpected_watchdog(console):
        first = work / "attempt1"
        first.mkdir(exist_ok=True)
        for name in ("uart0.log", "uart1.bin", "qemu.log"):
            if (work / name).exists():
                (work / name).replace(first / name)
        fatal = [line for line in console.splitlines() if line.startswith("FATAL watchdog")]
        note = (f"node A repeated once: the first run had a start after a WATCHDOG reset that "
                f"this scenario does not cause (host load? QEMU runs without -icount): "
                f"{fatal[:3]}; its files are in {first}\n")
        (work / "repeated.txt").write_text(note, encoding="utf-8")
        warnings.warn(note.rstrip(), stacklevel=1)  # in pytest's warnings summary, every run
        result, console, slots, stacks, can_stats = _run_node_a(target_build, work, image)
    path = work / "uart0.log"
    _check_starts(console, path, ["POWER_ON"])
    if result.ended != "matched":
        pytest.fail(f"node A never reported {RUN_SECONDS} s alive ({result.ended}); see "
                    f"{path}\n{_tail(console)}", pytrace=False)
    frames, mirror = decode(work / "uart1.bin")
    return NodeRun(console, path, frames, mirror, slots, stacks, can_stats)


def _pack(raw: bytes, version: str = "1.0.0") -> bytes:
    return image_format.pack(raw, image_format.parse_version(version),
                             image_format.TARGETS["mps2-an385"])


def test_node_a_is_adopted_and_runs_40_s_across_the_tick_wrap_without_a_fault(node_a):
    console = node_a.console
    assert len(_NODE_START.findall(console)) == 1, "the node started more than once"
    assert "select: adopted the image in slot A as the confirmed one (factory state)" in console
    assert ("I main: linked for slot A: vector table 0x21002100, entry VTOR 0x21002100 MSP "
            "0x2001ff00 PRIMASK 0 CONTROL 0") in console
    assert "I main: reset cause POWER_ON" in console
    assert "I main: hand-off slot A confirmed attempt 0, image 1.0.0, event adopt" in console
    assert "I main: CAN: lib/can's controller model at 500 kbit/s, the wire on UART1" in console
    for second in range(1, RUN_SECONDS + 1):
        assert re.search(ALIVE.format(second), console), f"no alive line at {second} s"
    trouble = _TROUBLE.findall(console)
    assert not trouble, f"see {node_a.path}: {trouble[:5]}"

    # The tick wrapped once, and every heartbeat after it counts on from 0.
    ticks = [frame.raw["TickCount"] for frame in named(node_a.frames, "BMS_Heartbeat")]
    wraps = [(before, after) for before, after in zip(ticks, ticks[1:]) if after < before]
    assert len(wraps) == 1, f"tick count went down {len(wraps)} times: {wraps[:5]}"
    before, after = wraps[0]
    assert before > 0xFFFFFFFF - 1000 and after < 1000, wraps
    assert ticks[0] > 0xFFFFFFFF - 20 * 1000 and ticks[-1] > (RUN_SECONDS - 21) * 1000

    # No DTC ever, and no task missed a period (host load? QEMU runs without -icount).
    faults = {(frame.raw["FaultActive"], frame.raw["FaultConfirmed"])
              for frame in named(node_a.frames, "BMS_Fault")}
    assert faults == {(0, 0)}, f"DTCs {faults}"
    overruns = {(frame.raw["TaskIndex"], frame.raw["TaskOverruns"])
                for frame in named(node_a.frames, "BMS_TaskStats") if frame.raw["TaskOverruns"]}
    assert not overruns, f"overruns (task index, count) {overruns} (host load?)"

    # UART1 is a file here (no bridge): its receiver is on, and 40 s of it took in nothing. No
    # SYNC came, so the node repeated ONLINE all along (cm3_can.h, THE EPOCH): one every 200 ms
    # of guest time, so far more than two. Not a rate, but a count against another count of the
    # guest: at most one ONLINE per 4 of the node's 10 ms heartbeat periods (one per 20 is
    # right). The margin is wide because on a loaded host TIMER1 and the tick need not keep
    # step (QEMU without -icount): a review run measured 352 ONLINEs against about 4,000
    # heartbeats, under the bound of 1,000; a repeat 10 times too fast sends about 2,000.
    stats = node_a.can_stats
    received = (stats["link_rx_packets"], stats["link_bad"], stats["rx_before_sync"],
                stats["model_rx_frames"], stats["rx_delivered"], stats["link_rx_delivered"])
    assert received == (0, 0, 0, 0, 0, 0), f"UART1 received {stats}"
    assert stats["link_synced"] == 0 and stats["link_onlines"] > 2, stats
    heartbeats = node_a.slots["BMS_Heartbeat"].produced
    assert stats["link_onlines"] <= heartbeats // 4, \
        f"ONLINE repeated too often: {stats['link_onlines']} against {heartbeats} heartbeats"
    # Every frame went through the model, which sent each at its first attempt (a lone node it
    # acknowledges), and TIMER1's one-shots kept waking it. The stop can fall inside a pass,
    # after it counted a TX_DONE and before it copied the model's count: tx_done may lead by up
    # to a pass's completions (cm3node.read_can_stats). late_resyncs is not asserted: the
    # timer's latency in QEMU is enough to make a pass late by a frame time (docs/target.md).
    assert stats["tx_done"] > 0, f"the model's counts {stats}"
    assert 0 <= stats["tx_done"] - stats["model_tx_frames"] <= cm3node.CAN_TX_MAILBOXES, \
        f"the model's counts {stats}"
    assert (stats["tx_attempts_failed"], stats["tx_aborted"], stats["tx_refused"],
            stats["mirror_dropped"]) == (0, 0, 0, 0), f"the model's counts {stats}"
    assert stats["timer_wakeups"] > 0, f"the model's counts {stats}"
    print(f"can: {stats}")


def test_the_mirror_of_node_a_decodes_whole(node_a):
    mirror = node_a.mirror
    assert not mirror.bad, f"{len(mirror.bad)} bad blocks, the first {mirror.bad[0]}"
    assert mirror.tail_bytes < canmirror.WIRE_LEN, "more than one packet cut by the power-off"
    # Thousands of frames: the 10 ms heartbeat and pack status alone, 40 s of them.
    assert len(node_a.frames) > 2 * 100 * RUN_SECONDS
    # Among them the link's control packets, neither frames nor bad: the ONLINEs of the one start
    # (THE EPOCH), every one the node counted when it was stopped (but one, if the ring still
    # held it).
    values = {packet.value for packet in mirror.control}
    assert len(values) == 1 and isinstance(next(iter(values)), canmirror.Online), values
    assert len(mirror.control) >= node_a.can_stats["link_onlines"] - 1, \
        (len(mirror.control), node_a.can_stats)

    # The heartbeats against what the node itself counted for their slot when it was stopped.
    # A value the node replaced before it went out (lib/can/can_txq.h: superseded) leaves a gap
    # in the counters that is no loss of the mirror; QEMU without -icount lets that happen when
    # the transmit task misses a whole 10 ms period on a loaded host. So: the counters only go
    # up; every value missing from the mirror was replaced in the node; the mirror holds every
    # heartbeat the node sent (and at most the ones still in flight: completed by a pass of the
    # controller model, not yet counted by the transmit task); and replacements are rare.
    heartbeats = [frame.raw["PeriodCounter"] for frame in named(node_a.frames, "BMS_Heartbeat")]
    counts = node_a.slots["BMS_Heartbeat"]
    print(f"heartbeats in the mirror {len(heartbeats)}, first {heartbeats[0]}; "
          f"in the node {counts}")
    assert counts.produced == counts.sent + counts.superseded + counts.pending, counts
    steps = [(a, b) for a, b in zip(heartbeats, heartbeats[1:]) if b <= a]
    assert not steps, f"heartbeat counters not increasing {steps[:5]}"
    missing = (heartbeats[0] - 1) + sum(b - a - 1 for a, b in zip(heartbeats, heartbeats[1:]))
    gaps = [(a, b) for a, b in zip([0, *heartbeats], heartbeats) if b != a + 1]
    assert missing <= counts.superseded, \
        f"{missing} heartbeats missing from the mirror, {counts} in the node; gaps {gaps[:5]}"
    assert counts.sent <= len(heartbeats) <= counts.sent + counts.pending, \
        f"{len(heartbeats)} heartbeats in the mirror, {counts} in the node"
    assert counts.superseded <= MAX_SUPERSEDED, \
        f"{counts.superseded} heartbeats replaced before they went out (host load?): {counts}"
    assert heartbeats[-1] >= 100 * RUN_SECONDS - 100

    # The protected messages: every frame E2E OK, but for the value the node replaced before
    # it went out (the same superseded count as the heartbeat's, per slot): the receiver
    # (max_delta_counter 1) then sees the counter jump and says WRONGSEQUENCE for the next
    # frame, whose CRC is still good, and is back in step from it on. So the counters must only
    # skip what the node replaced, and every verdict that is not OK must be such a jump.
    for name in E2E_MESSAGES:
        _check_e2e(named(node_a.frames, name), node_a.slots[name], name)
    assert {frame.signals["PackState"] for frame in named(node_a.frames, "BMS_PackStatus")[50:]} \
        == {"NORMAL"}

    infos = {(frame.signals["ActiveSlot"], frame.signals["ResetCause"])
             for frame in named(node_a.frames, "BMS_NodeInfo")}
    assert infos == {("A", "POWER_ON")}, infos
    boots = {(frame.signals["BootMode"], frame.signals["BootEvent"],
              frame.signals["BootEventSlot"], frame.signals["ConfirmState"],
              frame.raw["ImageVersionMajor"], frame.raw["ImageVersionMinor"],
              frame.raw["ImageVersionPatch"])
             for frame in named(node_a.frames, "BMS_BootInfo")}
    assert boots == {("CONFIRMED", "ADOPT", "A", "NOT_NEEDED", 1, 0, 0)}, boots


def _check_e2e(frames: list[DecodedFrame], counts: SlotCounts, name: str) -> None:
    """The E2E verdicts of one protected message's `frames`, against its slot's `counts`
    (see test_the_mirror_of_node_a_decodes_whole)."""
    print(f"{name}: {len(frames)} frames in the mirror; in the node {counts}")
    assert counts.superseded <= MAX_SUPERSEDED, \
        f"{name}: {counts.superseded} values replaced before they went out (host load?): {counts}"
    assert counts.sent <= len(frames) <= counts.sent + counts.pending, \
        f"{name}: {len(frames)} frames in the mirror, {counts} in the node"
    assert all(frame.e2e is not None for frame in frames), f"{name}: a frame without E2E"
    counters = [frame.e2e.counter for frame in frames]
    skipped = [(n, (b - a - 1) % E2E_COUNTER_MODULO)
               for n, (a, b) in enumerate(zip([E2E_COUNTER_BEFORE_FIRST, *counters], counters))
               if (b - a - 1) % E2E_COUNTER_MODULO]
    missing = sum(count for _, count in skipped)
    assert missing <= counts.superseded, \
        f"{name}: {missing} counter values skipped (at frames {skipped[:5]}), {counts} in the node"
    jumps = {n for n, _ in skipped}
    bad = [(n, frame.e2e) for n, frame in enumerate(frames)
           if frame.e2e.status != e2e.Status.OK
           and not (frame.e2e.status == e2e.Status.WRONGSEQUENCE and frame.e2e.crc_ok
                    and n in jumps)]
    assert not bad, f"{name}: {len(bad)} of {len(frames)} not E2E OK, the first {bad[0]}"


def test_task_stats_give_every_task_a_peak_inside_its_stack(node_a):
    names = list(TASK_STACKS)
    latest: dict[str, int] = {}
    for frame in named(node_a.frames, "BMS_TaskStats"):
        latest[names[frame.raw["TaskIndex"]]] = frame.raw["TaskStackPeak"]
    assert sorted(latest) == sorted(names), f"TaskStats for {sorted(latest)} only"
    for task, peak in latest.items():
        configured = node_a.stacks[task].configured
        assert 0 < peak < configured, f"{task}: peak {peak} of {configured} bytes"


def test_stack_methods_a_and_b_agree(node_a):
    """Method A (the node's report, BMS_TaskStats) and method B (the stopped guest's stacks,
    scanned here): see the module's text."""
    names = list(TASK_STACKS)
    latest: dict[str, int] = {}
    for frame in named(node_a.frames, "BMS_TaskStats"):
        latest[names[frame.raw["TaskIndex"]]] = frame.raw["TaskStackPeak"]
    report = []
    for task in names:
        b = node_a.stacks[task]
        report.append(f"{task}: A {latest[task]} B {b.peak} of {b.configured} at "
                      f"0x{b.address:08x}")
    print("\n".join(report))
    for task in names:
        a, b = latest[task], node_a.stacks[task]
        assert 0 < b.peak < b.configured, report
        assert a <= b.peak <= a + STACK_TOLERANCE, report
    # The idle task's stack is the kernel's 256 words; the others are app.c's 512.
    assert node_a.stacks["IDLE"].configured in (1020, 1024)
    assert all(node_a.stacks[task].configured in (2044, 2048) for task in names if task != "IDLE")


def test_the_console_build_id_is_the_elfs(node_a, target_build):
    found = re.findall(r"I main: build (\S+)$", node_a.console, re.MULTILINE)
    assert found == [build_id(target_build["node_a.elf"])]


# ---------------------------------------------------------------- updates with the node images


def _mirror_of_run(board, run: int) -> list[DecodedFrame]:
    frames, mirror = decode(board.dir / f"run{run}" / "uart1.bin")
    assert not mirror.bad, f"run {run}: bad blocks {mirror.bad[:3]}"
    return frames


def test_node_b_staged_confirms_after_its_window_then_starts_confirmed(board):
    assert board.factory(board.image("node", "a"))["event"] == "adopt"
    staged = board.stage(board.image("node", "b", "2.0.0"))
    assert (staged["target"], staged["slot"]) == ("mps2-an385", "B")

    console = board.power_on(r"I app: confirmed: slot B, image 2\.0\.0, is the active image",
                             repeat=True)
    path = board.dir / f"run{board.runs}" / "uart0.log"
    _check_starts(console, path, ["POWER_ON"])
    assert "select: slot B as a trial, attempt 1 of 3, image 2.0.0" in console
    assert ("I main: linked for slot B: vector table 0x21102100, entry VTOR 0x21102100 MSP "
            "0x2001ff00 PRIMASK 0 CONTROL 0") in console
    assert "I main: hand-off slot B trial attempt 1, image 2.0.0, event none" in console
    # The confirm waits for the trial's window (app.c: 5 s in good health), in guest time.
    window = re.search(r"^\[ *([0-9.]+)\] I app: trial in slot B ran 5 s in good health: "
                       r"writing its confirm$", console, re.MULTILINE)
    assert window and float(window[1]) >= 5.0, console[-2000:]
    assert not _TROUBLE.findall(console), _TROUBLE.findall(console)[:5]
    found = re.findall(r"I main: build (\S+)$", console, re.MULTILINE)
    assert found == [build_id(board.build["node_b.elf"])]
    trial = {(frame.signals["BootMode"], frame.raw["BootAttempt"])
             for frame in named(_mirror_of_run(board, board.runs), "BMS_BootInfo")}
    assert ("TRIAL", 1) in trial, trial
    reading = board.readings_agree()
    assert reading["metadata"]["event"] == "confirm"
    assert [slot["state"] for slot in reading["slots"]] == ["previous", "confirmed"]

    # The power-off was the kill at the confirm; the next power-on starts B, confirmed.
    console = board.power_on(ALIVE.format(2), repeat=True)
    path = board.dir / f"run{board.runs}" / "uart0.log"
    _check_starts(console, path, ["POWER_ON"])
    assert "select: slot B, the confirmed image, image 2.0.0" in console
    assert "I main: hand-off slot B confirmed attempt 0, image 2.0.0, event none" in console
    assert "trial in slot B" not in console
    assert not _TROUBLE.findall(console), _TROUBLE.findall(console)[:5]
    frames = _mirror_of_run(board, board.runs)
    assert {frame.signals["ActiveSlot"] for frame in named(frames, "BMS_NodeInfo")} == {"B"}
    assert {frame.signals["BootMode"] for frame in named(frames, "BMS_BootInfo")} == {"CONFIRMED"}


def test_a_faulting_trial_behind_node_a_is_rolled_back_and_node_a_reports_it(board):
    board.factory(board.image("node", "a"))
    board.stage(board.pack(board.payload("fault", "b"), "2.0.0"))

    console = board.power_on(ALIVE.format(2), repeat=True, expected_starts=("IMAGE_FAULT",) * 3,
                             expected_fatal=("FATAL UsageFault",) * 3)
    path = board.dir / f"run{board.runs}" / "uart0.log"
    _check_starts(console, path, ["POWER_ON", "IMAGE_FAULT", "IMAGE_FAULT", "IMAGE_FAULT"])
    for attempt in (1, 2, 3):
        assert f"select: slot B as a trial, attempt {attempt} of 3, image 2.0.0" in console
    assert len(re.findall(r"^FATAL UsageFault", console, re.MULTILINE)) == 3
    assert ("select: rolled back: the trial in slot B used its 3 attempts without confirming "
            "itself and is rejected") in console
    assert "I main: reset cause IMAGE_FAULT" in console
    assert "I main: hand-off slot A confirmed attempt 0, image 1.0.0, event rollback" in console
    assert "W app: the bootloader rolled back before this start (ROLLBACK of slot B)" in console
    node = console[_NODE_START.search(console).start():]
    assert "FATAL" not in node and "assert" not in node
    frames = _mirror_of_run(board, board.runs)
    boots = {(frame.signals["BootMode"], frame.signals["BootEvent"],
              frame.signals["BootEventSlot"]) for frame in named(frames, "BMS_BootInfo")}
    assert boots == {("CONFIRMED", "ROLLBACK", "B")}, boots
    infos = {(frame.signals["ActiveSlot"], frame.signals["ResetCause"])
             for frame in named(frames, "BMS_NodeInfo")}
    assert infos == {("A", "IMAGE_FAULT")}, infos
    reading = board.readings_agree()
    assert reading["metadata"]["event"] == "rollback"
    assert [slot["state"] for slot in reading["slots"]] == ["confirmed", "rejected"]
