# SPDX-License-Identifier: MIT
"""Node A's telemetry on a CAN bus of the host: the Cortex-M3 node in QEMU as one participant of
the test's UDP bus, through the bridge (fcn_tools.canbridge), and the test as another.

Nothing here sends to the node, which only transmits: every frame its CAN controller completes
goes to UART1 as a FRAME_OUT packet (platform/cm3/cm3_can.c). UART1 is a TCP client of the bridge
(TargetBoard.bridged(), conftest.py), which sends each FRAME_OUT on the bus from a slot of its
own, as a node sends its frames, and keeps every byte the guest wrote in uart1.bin. The test
opens the bus before QEMU starts and reads it in a thread of its own (fcn_tools.bus.BusReader),
so that its socket does not overflow.

Node A, adopted from lib/boot's factory state, runs RUN_SECONDS of guest time. Once it has run
PAUSE_AT seconds, the bridge's guest reader stops reading while the guest goes on transmitting,
until its socket holds more than BACKLOG_RINGS times the node's transmit ring, or PAUSE_MAX_S of
host time pass: the bytes wait in the TCP connection's buffers, which hold far more than that
(fcn_tools.canbridge, THE CONNECTION). The backlog then reaches the bus in slices paced by the
test's own reader (SLICE_PACKETS), so that the test's socket can hold it. At RUN_SECONDS the CPU
is stopped over QMP, the controller's counts and the transmit queue's slot counters are copied
out, and the board is powered off. The test asserts:

  - the bus carried exactly what UART1 carried: the frames the test received, in their order,
    are the FRAME_OUT packets of uart1.bin, and the bridge sent every one (canbridge.json);
  - the pause meant something: more bytes waited in the connection than the node's transmit
    ring holds (the size of cm3_can.c's s_mirror in the ELF), so that without the connection's
    buffering the ring would have overflowed;
  - the pause cost no frame: mirror_dropped is 0 in the node (its ring never filled), and the
    heartbeat counters on the bus skip only values the node itself replaced;
  - the telemetry from the bus decodes with the DBC and passes E2E as test_node_cm3.py judges
    it from the mirror file.

QEMU runs without -icount: no time here is a figure. The pause is the harness's own, and the
bytes that waited during it (printed) depend on the host. The run is repeated once, from
factory state, if its only fault is a start after a WATCHDOG reset (conftest.py,
repeat_on_watchdog()). The run's files (uart0.log, qemu.log, uart1.bin, canbridge.json) stay in
the artifacts directory.
"""
from __future__ import annotations

import dataclasses
import fcntl
import json
import struct
import termios
import threading
import time

import can
import pytest

from fcn_tools import bus as bus_module
from fcn_tools import canbridge, canmirror, cm3node, elf
from fcn_tools.decode import Decoder

from test_node_cm3 import (ALIVE, E2E_MESSAGES, MAX_SUPERSEDED, SLOTS, _check_e2e, _check_starts,
                           _TROUBLE, named, slot_counts)

pytestmark = [pytest.mark.target, pytest.mark.timeout(600)]

#: Guest seconds node A runs, and the second at which the bridge's reader pauses.
RUN_SECONDS = 10
PAUSE_AT = 3
#: The bridge's guest reader does not read until its socket holds more than BACKLOG_RINGS times
#: node A's transmit ring (an outcome, so that the backlog asserted below is not a near thing on
#: a loaded host, whose guest writes less in a given time), or until PAUSE_MAX_S of host time
#: pass, which keeps the pause inside the run (PAUSE_AT + PAUSE_MAX_S < RUN_SECONDS for a guest
#: that keeps up with the host's time). The pause is the harness's own; its length is printed,
#: never a figure.
BACKLOG_RINGS = 2
PAUSE_MAX_S = 6.0
#: After the pause the bridge's handler gets what its reader read SLICE_PACKETS packets at a
#: time, each slice once the test's reader has heard the bridge's frames to within SLICE_PACKETS.
#: The bridge sends what it decodes back to back, and the backlog (more than BACKLOG_RINGS rings:
#: over 800 frames) is more than the test's socket holds with the stock net.core.rmem_max (476
#: frames, fcn_tools.udpbus), so that unpaced, the test's reader thread, which shares the
#: interpreter with the bridge's threads, would have to keep pace with the burst, which a loaded
#: host does not always let it do. The backlog still waits whole in the connection, and the
#: reader's first read after the pause still takes it; only its way onto the bus is paced, as a
#: bus paces the frames of its nodes. A tester that loses frames all the same still fails.
SLICE_PACKETS = 100
#: How long a slice waits for the test's reader at most: far above what that takes; a reader
#: that has not caught up by then ends the pacing (ReaderPause._catch_up()). The bridge's close
#: ends it too, at once: the guest thread that waits here must end within close()'s
#: canbridge.JOIN_TIMEOUT_S, or the test would fail on the bridge for a stall of its own reader.
CATCH_UP_S = 10.0
#: How long a run may take to show what the test waits for: far above what it needs; never a
#: figure.
RUN_TIMEOUT_S = RUN_SECONDS + 120.0


def _key(message: can.Message) -> tuple:
    """What a frame is on the bus, without the time it was read."""
    return (message.arbitration_id, message.is_extended_id, message.is_remote_frame,
            message.dlc, bytes(message.data))


class ReaderPause:
    """Stops the bridge's guest reader once, until the guest's socket holds more than `backlog`
    bytes or `max_seconds` pass (`seconds`, how long it took): the next bytes it has read wait
    until then, and it reads nothing meanwhile. The bridge has no pause of its own, so this wraps
    its reader's handler of the bytes read (Bridge._take_guest_bytes, which writes uart1.bin and
    sends on the bus, and says that this test relies on it doing both), and reads its socket
    (Bridge._guest) and its count of frames sent (Bridge.frames_out), as only a test would. It
    records how many bytes the reader took in its first read after the pause: what the guest
    wrote meanwhile, up to one read's size (host-dependent). It hands the handler every read in
    slices, each once `reader`, the reader of the test's bus `tester`, has caught up with the
    bridge (SLICE_PACKETS)."""

    def __init__(self, bridge: canbridge.Bridge, tester: can.BusABC,
                 reader: bus_module.BusReader, backlog: int, max_seconds: float) -> None:
        self.backlog = backlog
        self.max_seconds = max_seconds
        self.seconds = 0.0
        self.over = threading.Event()
        self.backlog_bytes: int | None = None
        self._bridge = bridge
        self._tester = tester
        self._reader = reader
        self._paced = True
        self._take = bridge._take_guest_bytes
        bridge._take_guest_bytes = self._pausing

    def _queued(self) -> int:
        """The bytes waiting at the bridge's end of the guest's connection (FIONREAD)."""
        guest = self._bridge._guest
        return struct.unpack("i", fcntl.ioctl(guest.fileno(), termios.FIONREAD, bytes(4)))[0]

    def _pausing(self, data: bytes) -> None:
        if not self.over.is_set():
            start = time.monotonic()
            while self._queued() <= self.backlog and time.monotonic() - start < self.max_seconds:
                time.sleep(0.05)
            self.seconds = time.monotonic() - start
            self.over.set()
        elif self.backlog_bytes is None:
            self.backlog_bytes = len(data)
        # The stream decoder takes a packet split across two slices whole.
        step = SLICE_PACKETS * canmirror.WIRE_LEN
        for at in range(0, len(data), step):
            self._catch_up()
            self._take(data[at:at + step])

    def _catch_up(self) -> None:
        """Wait until the test's reader has heard all but SLICE_PACKETS of the frames the bridge
        sent: the test's socket then holds at most that many when the next slice goes out. The
        frames its socket lost count as heard, since they never arrive; the test fails on them.
        The reader's list is read without its lock: its length is all this needs, and only
        grows. A reader that does not catch up in CATCH_UP_S, or the bridge's close (it drains
        the guest through this method: Bridge._drain()), ends the pacing, so that the run goes on
        to the asserts, which say what the reader lost."""
        deadline = time.monotonic() + CATCH_UP_S
        closing = self._bridge._stop
        while self._paced and (self._bridge.frames_out - len(self._reader.frames)
                               - bus_module.receive_overflow(self._tester) > SLICE_PACKETS):
            if closing.is_set() or time.monotonic() >= deadline:
                self._paced = False
            closing.wait(0.001)


@dataclasses.dataclass
class Attempt:
    """What one bridged run of node A left: its run, the frames the test read from the bus, what
    the test's socket lost, the reader's pause, and what was copied out of the stopped guest."""
    run: object
    on_bus: list
    tester_overflow: int
    pause: ReaderPause
    can_stats: dict
    slots: dict


def _attempt(board, ports, image, ring_bytes: int) -> Attempt:
    board.factory(board.image("node", "a"))
    tester = bus_module.open_bus(f"udp:{ports.bus}")
    try:
        with bus_module.BusReader(tester) as reader:
            with board.bridged(ports) as run:
                started = run.board.wait_for(ALIVE.format(PAUSE_AT), RUN_TIMEOUT_S)
                assert started.ended == "matched", f"node A not {PAUSE_AT} s alive; see {run.path}"
                pause = ReaderPause(run.bridge, tester, reader, BACKLOG_RINGS * ring_bytes,
                                    PAUSE_MAX_S)
                assert pause.over.wait(RUN_TIMEOUT_S), "the bridge's reader never paused"
                ended = run.board.wait_for(ALIVE.format(RUN_SECONDS), RUN_TIMEOUT_S)
                assert ended.ended == "matched", f"node A not {RUN_SECONDS} s alive; see {run.path}"
                run.board.stop()
                can_stats = cm3node.read_can_stats(run.board, image, run.path / "can_stats.bin")
                slots = {name: slot_counts(run.board, image, slot, run.path / "slot.bin")
                         for name, slot in SLOTS.items()}
            on_bus = reader.stop()
        tester_overflow = bus_module.receive_overflow(tester)
    finally:
        tester.shutdown()
    return Attempt(run, on_bus, tester_overflow, pause, can_stats, slots)


def test_node_a_telemetry_reaches_the_bus_whole_through_the_bridge_across_a_reader_pause(
        board, ports):
    image = elf.read(board.build["node_a.elf"])
    ring_bytes = cm3node.local_symbol(image, "cm3_can.c", "s_mirror").size
    attempt = board.repeat_on_watchdog(lambda: _attempt(board, ports, image, ring_bytes))
    run, on_bus, pause = attempt.run, attempt.on_bus, attempt.pause
    can_stats, slots = attempt.can_stats, attempt.slots

    console = run.board.uart0()
    _check_starts(console, run.path / "uart0.log", ["POWER_ON"])
    assert not _TROUBLE.findall(console), _TROUBLE.findall(console)[:5]
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    mirror = canmirror.read_file(run.path / canbridge.UART1_FILE)
    print(f"frames on the bus {len(on_bus)}; bridge {counters}; node {can_stats}; after the "
          f"{pause.seconds:.1f} s pause the reader took {pause.backlog_bytes} B at once "
          f"(host-dependent; the node's ring holds {ring_bytes} B)")

    # The pause happened while the guest was transmitting (host time; the harness's own), and
    # the guest wrote more meanwhile than its own ring holds: without the connection's buffers
    # the ring would have overflowed, so mirror_dropped == 0 below shows that they held it.
    assert counters["max_guest_silence_s"] >= pause.seconds, counters
    assert pause.backlog_bytes is not None, "no read of the bridge's reader after its pause"
    assert pause.backlog_bytes > ring_bytes, (
        f"{pause.backlog_bytes} B waited during the {pause.seconds:.1f} s pause, no more than "
        f"the node's {ring_bytes} B ring holds: the guest ran too little meanwhile on this host "
        f"to show anything")

    # The bus carried exactly what UART1 carried, in its order.
    assert not mirror.bad, f"{len(mirror.bad)} bad blocks in uart1.bin, the first {mirror.bad[0]}"
    assert mirror.tail_bytes < canmirror.WIRE_LEN, "more than one packet cut by the stop"
    overflow = attempt.tester_overflow
    assert overflow == 0, f"the test's own bus socket lost {overflow} frames"
    assert (counters["link_bad"], counters["bus_tx_failed"]) == (0, 0), counters
    assert counters["frames_out"] == len(mirror.frames), counters
    sent, carried = [_key(m) for m in mirror.frames], [_key(m) for m in on_bus]
    first = next((i for i, (a, b) in enumerate(zip(sent, carried)) if a != b), None)
    assert sent == carried, (f"{len(mirror.frames)} frames in uart1.bin, {len(on_bus)} on the "
                             f"bus; first difference at {first}")

    # The pause cost no frame: the node's ring never overflowed.
    assert can_stats["mirror_dropped"] == 0, can_stats

    # The telemetry, decoded from the bus with the DBC and E2E as test_node_cm3 decodes the
    # mirror file: every frame known, the heartbeat counters skipping only what the node replaced.
    decoder = Decoder()
    frames = [decoder.decode(message) for message in on_bus]
    unknown = [message for message, frame in zip(on_bus, frames) if frame is None]
    assert not unknown, f"{len(unknown)} frames not in the DBC, the first {unknown[0]}"
    heartbeats = [frame.raw["PeriodCounter"] for frame in named(frames, "BMS_Heartbeat")]
    counts = slots["BMS_Heartbeat"]
    assert counts.produced == counts.sent + counts.superseded + counts.pending, counts
    steps = [(a, b) for a, b in zip(heartbeats, heartbeats[1:]) if b <= a]
    assert not steps, f"heartbeat counters not increasing {steps[:5]}"
    missing = (heartbeats[0] - 1) + sum(b - a - 1 for a, b in zip(heartbeats, heartbeats[1:]))
    assert missing <= counts.superseded, f"{missing} heartbeats missing from the bus, {counts}"
    assert counts.sent <= len(heartbeats) <= counts.sent + counts.pending, \
        f"{len(heartbeats)} heartbeats on the bus, {counts} in the node"
    assert counts.superseded <= MAX_SUPERSEDED, f"{counts} (host load?)"
    assert heartbeats[-1] >= 100 * RUN_SECONDS - 100
    for name in E2E_MESSAGES:
        _check_e2e(named(frames, name), slots[name], name)
    infos = {(frame.signals["ActiveSlot"], frame.signals["ResetCause"])
             for frame in named(frames, "BMS_NodeInfo")}
    assert infos == {("A", "POWER_ON")}, infos
