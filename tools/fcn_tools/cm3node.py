# SPDX-License-Identifier: MIT
"""The node of the Cortex-M3 build as the host sees it from outside: where its stacks and counters
lie in its ELF, what a copy of them out of the stopped guest says, and what its CAN mirror says.
Shared by the node scenarios (tests/target/test_node_cm3.py) and bench/target.py.

TWO METHODS for a task's stack peak (docs/target.md, The measured figures):
  A  the node's own report: the kernel's high-water mark of one task, which app.c's health task
     takes by plat_stack_task() (platform/cm3/cm3_stack.c; plat_stack_report() gives the same
     figure for every task, and plat_reset()'s report prints it before a reset) and sends in
     that task's BMS_TaskStats, so in uart1.bin and, with a bridge, on the bus
     (task_stats_peaks(): the last frame of each task);
  B  the host's: each task's stack found in the ELF's symbol table (TASK_STACKS), copied out of
     the stopped guest (QMP memsave) and scanned for the kernel's 0xA5 paint (method_b()).
B is read after A's last frame of a task and a high-water mark only grows, so A <= B; what the
task pushed in between (an exception frame and the port's context save, without deeper code than
before) is at most STACK_TOLERANCE.

THE MAIN STACK (MSP). The reset handler paints it (platform/cm3/cm3_startup.c) and main() records
its peak just before the scheduler starts (cm3_stack.c's s_msp.main_peak); the first task to
start paints it again, and from then on only the handlers use it. read_msp() reads both: main()'s
peak as the node recorded it, and the handlers' peak by the same scan of the paint as
cm3_msp_peak_bytes() does, on the copy.

COUNTERS. read_counters() copies the node's own counters out of the stopped guest: the log ring's
(cm3_log_stats_t: lines, dropped, dropped bytes, peak), the CAN controller's (cm3_can_stats_t) and
heap_4's free bytes, minimum ever free and size (its array ucHeap; heap_4 sets the heap up at the
first pvPortMalloc(), and until then both counters read 0 and pxEnd is NULL). They are what
plat_reset()'s report prints (its "counts:" and "can model:" lines), read without a reset,
because a run that ends in a power-off has none. A static that several files define under one
name (s_stats) is found among the symbols of its own file. read_can_stats() reads every word of
cm3_can_stats_t by name (CAN_STATS), among them the link's receive and epoch counts and the
controller model's, and refuses an ELF whose struct has another size: cm3_can.h only ever
appends words, and each one appended is named here.

THE CONFIRM'S INPUTS. read_can_status() reads the status the controller model's pass publishes for
plat_can_get_status() (cm3_can.c's s_status: the error state, TEC and REC), and
read_update_monitor() the health task's update_monitor_t (app.c's s_update: where the confirm of a
trial stands and the periods that failed each of its conditions, app/update.h). Both are structs
of the arm-none-eabi build, which packs an enum into the bytes its values need: their layouts are
fixed here (CAN_STATUS, UPDATE_MONITOR), and an ELF whose symbol has another size is refused, as
for s_stats.

Nothing here is a time: QEMU runs without -icount.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from pathlib import Path

from . import canmirror, elf, qemu
from .decode import DecodedFrame, Decoder

#: The tasks in the order of BMS_TaskStats' TaskIndex (app.c, s_stats_tasks), each with the
#: symbol of its stack in the node ELF. The idle task's stack is the kernel's own
#: (configKERNEL_PROVIDED_STATIC_MEMORY): a static inside a function of tasks.c, which GCC names
#: with a suffix, so it is found by its prefix (stack_symbol()).
TASK_STACKS = {
    "can_rx": "s_rx_stack",
    "sensor": "s_sensor_stack",
    "process": "s_process_stack",
    "can_tx": "s_tx_stack",
    "health": "s_health_stack",
    "flash": "s_flash_stack",
    "IDLE": "uxIdleTaskStack",
    "diag": "s_diag_stack",
}
#: tskSTACK_FILL_BYTE: the kernel paints every stack with it when the task is created; the
#: reset handler paints the main stack with the same byte (CM3_STACK_PAINT, 0xA5A5A5A5).
STACK_FILL = 0xA5
#: Methods A and B may differ by this much (B >= A): what a task can push after A's last frame
#: without reaching deeper code than before, an exception frame and the context the port saves.
#: bench/target.py's margin (configured - peak - 64 B) keeps the same 64 B free for them.
STACK_TOLERANCE = 64
#: The words of cm3_can_stats_t (platform/cm3/cm3_can.h), in their order.
CAN_STATS = ("tx_done", "tx_aborted", "tx_refused", "mirror_dropped", "link_rx_packets",
             "link_bad", "rx_before_sync", "link_onlines", "link_synced", "rx_delivered",
             "rx_fifo_overruns", "rx_irqs", "wire_tx_drained_at_reset", "wire_tx_cut_at_reset",
             "model_tx_frames", "tx_attempts_failed", "late_resyncs", "state_changes",
             "state_events_merged", "passes", "timer_wakeups", "model_rx_frames", "wire_overruns",
             "rx_lost_fault", "link_rx_delivered", "sim_applied", "sim_refused", "bus_off_events")
#: PLAT_CAN_TX_MAILBOXES (platform/include/plat_can.h): the most frames one pass of the
#: controller model can complete, so the most by which tx_done can lead model_tx_frames when the
#: CPU is stopped inside a pass (read_can_stats).
CAN_TX_MAILBOXES = 8
#: CAN_CTRL_WIRE_QUEUE and CAN_CTRL_ACTION_QUEUE (lib/can/can_ctrl.h): the received frames one
#: pass of the model can deliver are at most those its wire queue holds when the pass starts and
#: those whose delivery is already queued as an action (the model counts a frame in rx_frames
#: when it queues its delivery, which a can_ctrl_wire_rx() between two passes can do). Their sum
#: is the most by which rx_delivered + rx_fifo_overruns can lead model_rx_frames when the CPU is
#: stopped inside a pass (read_can_stats).
CAN_WIRE_QUEUE = 64
CAN_ACTION_QUEUE = 16
#: plat_can_status_t (platform/include/plat_can.h) as arm-none-eabi lays it out: state (u8), tec
#: and rec (u16), rx_fifo_overruns (u32).
CAN_STATUS = struct.Struct("<BxHH2xI")
#: PLAT_CAN_ERROR_ACTIVE, _PASSIVE and PLAT_CAN_BUS_OFF, by the names can.status gives them.
CAN_STATES = ("active", "passive", "busoff")
#: update_monitor_t (app/update.h) as arm-none-eabi lays it out, its enums one byte each:
#: have_handoff, the hand-off (12 bytes, not decoded here), state, the six counts from
#: periods_needed to bus_off_count, confirm_status, the four counts of failed conditions, the
#: three 64-bit counts of acknowledged frames and by_routine.
UPDATE_MONITOR = struct.Struct("<B3x12sB3x6IB3x4I3QB7x")
#: The fields of UPDATE_MONITOR, in its order.
UPDATE_MONITOR_FIELDS = (
    "have_handoff", "handoff", "state", "periods_needed", "healthy_periods", "window_restarts",
    "periods", "requested_period", "bus_off_count", "confirm_status", "unsupervised_periods",
    "not_active_periods", "bus_off_periods", "unacked_periods", "tx_acked", "window_acked",
    "fewest_acked", "by_routine")
#: update_confirm_state_t (app/update.h), by the names of 22 FD 00's ConfirmState
#: (fcn_tools.diag.BootInfo.confirm_state).
CONFIRM_STATES = ("NOT_NEEDED", "WAITING", "CONFIRMING", "CONFIRMED", "FAILED")


class NodeImageError(LookupError):
    """The node ELF does not have a symbol where this module expects it."""


@dataclass(frozen=True)
class StackB:
    """A stack as method B reads it: its lowest address, its configured bytes (from its lowest
    word to the top the port aligns down to 8, as cm3_stack.c counts them), and its peak (the
    configured bytes less the 0xA5 paint left at its bottom, in whole words, as the kernel
    counts the high-water mark)."""
    address: int
    configured: int
    peak: int


@dataclass(frozen=True)
class MspFigures:
    """The main stack: its size, main()'s peak before the scheduler (the node's own record), and
    the handlers' peak since the first task started (the paint scanned on the copy), in bytes."""
    size: int
    main_peak: int
    handler_peak: int


@dataclass(frozen=True)
class NodeCounters:
    """The node's own counters at the stop (see the module text)."""
    log_lines: int
    log_dropped: int
    log_dropped_bytes: int
    log_ring_peak: int
    can_done: int
    can_aborted: int
    can_refused: int
    #: cm3_can_stats_t's mirror_dropped: packets of the UART1 wire's ring that had no room.
    can_wire_tx_dropped: int
    #: The model's frames sent and attempts destroyed (low 32 bits).
    can_model_tx_frames: int
    can_tx_attempts_failed: int
    heap_set_up: bool
    heap_free: int
    heap_minimum_ever_free: int
    heap_total: int


def elf_build_id(path: str | Path) -> str:
    """The build id the ELF at `path` carries (platform/common/build_id.h: fcn_build_id)."""
    return elf.read(path).symbol_bytes("fcn_build_id").split(b"\0", 1)[0].decode("ascii")


def stack_symbol(image: elf.ElfFile, name: str) -> elf.Symbol:
    """The one symbol with a size called `name` or `name`.<suffix> (GCC's name for a static inside
    a function); NodeImageError if there is not exactly one."""
    found = [s for s in image.symbols
             if s.size and (s.name == name or s.name.startswith(name + "."))]
    if len(found) != 1:
        raise NodeImageError(f"{name}: {len(found)} symbols in the node ELF")
    return found[0]


def local_symbol(image: elf.ElfFile, source: str, name: str) -> elf.Symbol:
    """The local symbol `name` of the source file `source` (for example "cm3_log_ring.c"): in an
    ELF's symbol table each file's locals follow its STT_FILE symbol. NodeImageError if that
    file has no such symbol."""
    current = None
    for symbol in image.symbols:
        if symbol.type == elf.STT_FILE:
            current = symbol.name
        elif current == source and symbol.name == name and symbol.bind == elf.STB_LOCAL:
            return symbol
    raise NodeImageError(f"no local symbol {name} of {source} in the node ELF")


def method_b(data: bytes, address: int) -> StackB:
    """The figures of a stack whose bytes are `data`, at `address` (see StackB)."""
    size = len(data)
    configured = ((address + size - 4) & ~7) - address + 4
    painted = len(data) - len(data.lstrip(bytes([STACK_FILL])))
    return StackB(address, configured, configured - (painted // 4) * 4)


def _copy(board: qemu.Board, address: int, size: int, scratch: Path) -> bytes:
    """`size` bytes of the stopped guest at `address`, through a scratch file that is removed."""
    data = board.memsave(address, size, scratch)
    scratch.unlink()
    return data


def read_stacks(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> dict[str, StackB]:
    """Method B for every task of TASK_STACKS, on the stopped guest `board` running `image`."""
    stacks = {}
    for task, name in TASK_STACKS.items():
        symbol = stack_symbol(image, name)
        stacks[task] = method_b(_copy(board, symbol.value, symbol.size, scratch), symbol.value)
    return stacks


def read_msp(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> MspFigures:
    """The main stack's figures (MspFigures) on the stopped guest `board` running `image`: the
    region between the linker's __stack_bottom and __stack_top, and cm3_stack.c's s_msp."""
    bottom = image.symbol("__stack_bottom").value
    top = image.symbol("__stack_top").value
    region = _copy(board, bottom, top - bottom, scratch)
    words = len(region) // 4
    unused = 0
    while unused < words and region[4 * unused:4 * unused + 4] == bytes([STACK_FILL]) * 4:
        unused += 1
    record = local_symbol(image, "cm3_stack.c", "s_msp")
    size, main_peak, _ = struct.unpack("<3I", _copy(board, record.value, 12, scratch))
    if size != top - bottom and size != 0:
        raise NodeImageError(f"s_msp says the main stack has {size} bytes, the ELF "
                             f"{top - bottom}")
    return MspFigures(top - bottom, main_peak, (words - unused) * 4)


def read_counters(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> NodeCounters:
    """The node's own counters on the stopped guest `board` running `image` (module text)."""
    def words(source: str, name: str, count: int) -> tuple[int, ...]:
        symbol = local_symbol(image, source, name)
        return struct.unpack(f"<{count}I", _copy(board, symbol.value, 4 * count, scratch))

    log = words("cm3_log_ring.c", "s_stats", 4)
    can = read_can_stats(board, image, scratch)
    (heap_end,) = words("heap_4.c", "pxEnd", 1)
    (free,) = words("heap_4.c", "xFreeBytesRemaining", 1)
    (minimum,) = words("heap_4.c", "xMinimumEverFreeBytesRemaining", 1)
    return NodeCounters(*log, can_done=can["tx_done"], can_aborted=can["tx_aborted"],
                        can_refused=can["tx_refused"], can_wire_tx_dropped=can["mirror_dropped"],
                        can_model_tx_frames=can["model_tx_frames"],
                        can_tx_attempts_failed=can["tx_attempts_failed"],
                        heap_set_up=heap_end != 0, heap_free=free,
                        heap_minimum_ever_free=minimum,
                        heap_total=local_symbol(image, "heap_4.c", "ucHeap").size)


def read_can_stats(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> dict[str, int]:
    """cm3_can.c's counts (cm3_can_stats_t) in the guest `board` running `image`, by the names of
    CAN_STATS; NodeImageError if the ELF's s_stats is not that many words. Stop the CPU first
    for counts of one moment; a running guest gives each word as it was when read. A stop can
    still fall inside a pass of the controller model (QMP stops the CPU wherever it is), where
    tx_done already counts the frames the pass completed and model_tx_frames, copied at the
    pass's end, does not yet: so tx_done - model_tx_frames is 0 to CAN_TX_MAILBOXES, and
    rx_delivered + rx_fifo_overruns - model_rx_frames, the received frames, 0 to
    CAN_WIRE_QUEUE + CAN_ACTION_QUEUE."""
    symbol = local_symbol(image, "cm3_can.c", "s_stats")
    if symbol.size != 4 * len(CAN_STATS):
        raise NodeImageError(f"cm3_can.c's s_stats has {symbol.size} bytes, CAN_STATS names "
                             f"{len(CAN_STATS)} words")
    words = struct.unpack(f"<{len(CAN_STATS)}I", _copy(board, symbol.value, symbol.size, scratch))
    return dict(zip(CAN_STATS, words))


def _struct_of(board: qemu.Board, image: elf.ElfFile, source: str, name: str,
               layout: struct.Struct, scratch: Path) -> tuple:
    symbol = local_symbol(image, source, name)
    if symbol.size != layout.size:
        raise NodeImageError(f"{source}'s {name} has {symbol.size} bytes, its layout here "
                             f"{layout.size}")
    return layout.unpack(_copy(board, symbol.value, symbol.size, scratch))


def read_can_status(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> dict:
    """The CAN controller's status as cm3_can.c last published it (s_status, CAN_STATUS) in the
    stopped guest `board` running `image`: `state` by name (CAN_STATES), `tec`, `rec` and
    `rx_fifo_overruns`. It is what plat_can_get_status() gives the node's tasks, as of the
    model's last pass."""
    state, tec, rec, overruns = _struct_of(board, image, "cm3_can.c", "s_status", CAN_STATUS,
                                           scratch)
    return {"state": CAN_STATES[state] if state < len(CAN_STATES) else state, "tec": tec,
            "rec": rec, "rx_fifo_overruns": overruns}


def read_update_monitor(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> dict:
    """The node's update monitor (app.c's s_update, UPDATE_MONITOR) in the guest `board` running
    `image`, by the names of update_monitor_t's members: `state` by name (CONFIRM_STATES),
    `have_handoff` and `by_routine` as booleans, `handoff` the hand-off's raw bytes. Stop the
    guest for a consistent copy; a running guest gives one only of the single bytes (`state`),
    which the health task may change between the copy's words."""
    monitor = dict(zip(UPDATE_MONITOR_FIELDS,
                       _struct_of(board, image, "app.c", "s_update", UPDATE_MONITOR, scratch)))
    state = monitor["state"]
    monitor["state"] = CONFIRM_STATES[state] if state < len(CONFIRM_STATES) else state
    monitor["have_handoff"] = bool(monitor["have_handoff"])
    monitor["by_routine"] = bool(monitor["by_routine"])
    return monitor


def decode_mirror(path: str | Path) -> tuple[list[DecodedFrame], canmirror.Mirror, int]:
    """The frames of the UART1 mirror file `path`, decoded and E2E-checked in their order; the
    mirror (its bad blocks, its tail); and the count of frames the DBC does not know (left
    out of the frames)."""
    mirror = canmirror.read_file(path)
    decoder = Decoder()
    decoded = [decoder.decode(message) for message in mirror.frames]
    frames = [frame for frame in decoded if frame is not None]
    return frames, mirror, len(decoded) - len(frames)


def task_stats_peaks(frames: list[DecodedFrame]) -> dict[str, int]:
    """Method A: each task's stack peak in the last BMS_TaskStats it sent, by task name
    (TASK_STACKS' order is TaskIndex's)."""
    names = list(TASK_STACKS)
    peaks: dict[str, int] = {}
    for frame in frames:
        if frame.name == "BMS_TaskStats":
            peaks[names[frame.raw["TaskIndex"]]] = frame.raw["TaskStackPeak"]
    return peaks
