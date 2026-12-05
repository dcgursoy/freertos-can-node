# SPDX-License-Identifier: MIT
"""fcn_tools.canbridge, the bridge between the Cortex-M3 node's UART1 and the CAN bus, against
a fake guest: a TCP client of the bridge, as QEMU is, that writes the node's packets and decodes
what the bridge writes with the host-to-node codec of fcn_tools.canmirror. The bus is a real UDP
bus of the test's own ports, with the bridge in one slot and the test's tester in another.

Every socket is real, so the tests wait for outcomes (a counter reaching a value, a packet
arriving), each bounded by WAIT_S, and never for a time. The guest that stops reading asks for
a small receive buffer before it connects, which bounds what the kernel takes before the
bridge's writer waits; how much that is, and how much more the kernel takes later, depends on
the host, so those tests assert only what holds whatever it is. Where a test needs the queue
or the stream exactly, it holds a thread of the bridge itself (its lock, or its writer inside
a packet: HeldWriter), a seam into the bridge's internals that makes the order certain. The
test of the writer's wait for a guest calls it on a full Unix socket, which no timer empties.

The sim port's tests drive the bridge with the unchanged client, fcn_tools.simctl.SimControl,
against a fake guest that answers every SIM with a SIM_DONE (SimGuest); what can.status and the
errors look like is compared with what a host node, started for the purpose, answers.
"""
from __future__ import annotations

import json
import os
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import can
import pytest

from fcn_tools import bus as bus_module
from fcn_tools import canbridge, canmirror, qemu, udpbus
from fcn_tools.canbridge import GUEST_QUEUE_FRAMES, AtSync, Bridge, BridgeError
from fcn_tools.node import EXIT_OK
from fcn_tools.simctl import SimControl, SimError
from fcn_tools.udpbus import UdpBus

LOOPBACK = "127.0.0.1"

#: The bound of every wait for an outcome: a host that has stopped, not a measurement.
WAIT_S = 20.0
#: The bound for the command line's child, which starts a Python and imports python-can before
#: it prints: with four sessions of this file at once on a busy host, 4 children in 80 printed
#: nothing within WAIT_S. As long as the other tests' bound for a command line.
CLI_TIMEOUT_S = 60.0
#: The receive buffer a guest that stops reading asks for (the kernel doubles it).
SMALL_RCVBUF = 4096
#: Frames the tester sends before it waits for the bridge to have read them all: far fewer
#: than the bridge's bus socket holds (476, fcn_tools.udpbus), so that pacing, not the host's
#: scheduling, keeps that socket from overflowing.
BURST = 100
#: The identifier of the numbered frames the tester sends.
TEST_ID = 0x123
#: The bytes of a FRAME_IN on the link, whatever its frame.
FRAME_IN_BYTES = 20
#: The time a SimControl of these tests waits for each answer: long enough that a slow host
#: does not make it send a repeatable command again, which would send the guest a second SIM.
SIM_TIMEOUT_S = WAIT_S / 3


def numbered(number: int) -> can.Message:
    """The tester's frame number `number`: its number in the data, little-endian."""
    return can.Message(arbitration_id=TEST_ID, is_extended_id=False,
                       data=struct.pack("<I", number))


def number_of(message: can.Message) -> int:
    assert message.arbitration_id == TEST_ID and message.dlc == 4, message
    return struct.unpack("<I", bytes(message.data))[0]


def wait_until(condition, what: str, timeout: float = WAIT_S) -> None:
    """Wait until `condition()` holds; fail, saying `what` was awaited, after `timeout`."""
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            pytest.fail(f"not within {timeout} s: {what}")
        time.sleep(0.005)


class FakeGuest:
    """The guest's side of UART1: connects to the bridge as QEMU does, writes bytes as the node
    would, and reads and decodes what the bridge writes. `rcvbuf`, if given, is set before the
    connection is made, as it has to be to bound the window."""

    def __init__(self, port: int, rcvbuf: int | None = None) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if rcvbuf is not None:
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, rcvbuf)
        self.sock.connect((LOOPBACK, port))
        self.sock.settimeout(0.05)
        self.sent = bytearray()
        self.decoder = canmirror.StreamDecoder(canmirror.HOST_TO_NODE)
        self.packets: list[canmirror.Packet] = []   # every packet decoded so far
        self.taken = 0                               # of which read() has returned these

    def write(self, data: bytes) -> None:
        self.sock.sendall(data)
        self.sent += data

    def online(self, nonce: int, version: int = canmirror.LINK_VERSION) -> None:
        self.write(canmirror.encode_online(nonce, version))

    def read(self, count: int, timeout: float = WAIT_S) -> list[canmirror.Packet]:
        """The next `count` packets the bridge writes. Every block must be a whole packet of
        the host's direction: the bridge never writes one into another."""
        deadline = time.monotonic() + timeout
        while len(self.packets) - self.taken < count:
            if time.monotonic() > deadline:
                pytest.fail(f"the guest got {len(self.packets) - self.taken} of {count} packets")
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            assert data, "the bridge closed the connection"
            for item in self.decoder.feed(data):
                assert isinstance(item, canmirror.Packet), f"a broken packet: {item}"
                self.packets.append(item)
        new = self.packets[self.taken:self.taken + count]
        self.taken += count
        return new

    def read_until_sync(self, nonce: int) -> list[canmirror.Packet]:
        """The packets up to and including the next SYNC(`nonce`)."""
        got: list[canmirror.Packet] = []
        while not got or got[-1].value != canmirror.Sync(nonce):
            got += self.read(1)
        return got

    def close(self) -> None:
        self.sock.close()


class HeldWriter:
    """Holds the bridge's guest writer inside the next packet it writes: it writes the first
    `split` bytes of it, then waits until release(). Every packet after that one is written as
    usual. Install it once the writer is idle (the last packet counted as written)."""

    def __init__(self, bridge: Bridge, split: int) -> None:
        self._real = bridge._write_whole
        self._split = split
        self.holding = threading.Event()
        self._released = threading.Event()
        bridge._write_whole = self._write

    def _write(self, guest: socket.socket, data: bytes) -> bool:
        if self.holding.is_set():
            return self._real(guest, data)
        written = self._real(guest, data[:self._split])
        self.holding.set()
        self._released.wait(WAIT_S)
        return written and self._real(guest, data[self._split:])

    def release(self) -> None:
        self._released.set()


class Closing(threading.Thread):
    """bridge.close() in a thread of its own, for a test that holds the bridge's lock."""

    def __init__(self, bridge: Bridge) -> None:
        super().__init__(daemon=True)
        self.bridge = bridge
        self.error: BaseException | None = None

    def run(self) -> None:
        try:
            self.bridge.close()
        except BaseException as error:  # noqa: BLE001 - the test reports it
            self.error = error


class SimGuest(FakeGuest):
    """A fake guest that reads all the time, in a thread of its own, and answers every SIM with
    a SIM_DONE, as the node's driver does: with its `state`, `tec`, `rec` and `counters` as the
    test sets them, and the fault the last SIM fault set. `answer` False keeps it silent, `ok`
    0 makes it refuse, `op` other than None answers with that op instead of the SIM's.

    It answers a SIM before read() returns it: whatever the test writes once it has read a SIM
    reaches the bridge behind that SIM's SIM_DONE, as a node answers before it can be reset.
    (Published first, an ONLINE the test wrote next could overtake the answer, and the bridge
    would rightly take the late SIM_DONE as the old start's.)"""

    def __init__(self, port: int, rcvbuf: int | None = None) -> None:
        super().__init__(port, rcvbuf)
        self.state = self.tec = self.rec = self.fault = 0
        self.counters = dict.fromkeys(canmirror.SIM_DONE_COUNTERS, 0)
        self.answer = True
        self.ok = 1
        self.op: int | None = None
        self._writing = threading.Lock()         # the test's writes and the answers
        self._arrived = threading.Condition()
        self._closing = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def write(self, data: bytes) -> None:
        with self._writing:
            super().write(data)

    def _serve(self) -> None:
        while not self._closing.is_set():
            try:
                data = self.sock.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            if not data:
                return
            for item in self.decoder.feed(data):
                if isinstance(item, canmirror.Packet) and item.type == canmirror.SIM:
                    self._on_sim(item.value)          # before read() can return it (above)
                with self._arrived:
                    self.packets.append(item)
                    self._arrived.notify_all()

    def _on_sim(self, sim: canmirror.Sim) -> None:
        if sim.op == canmirror.SIM_FAULT:
            self.fault = sim.arg
        if self.answer:
            self.write(canmirror.encode(canmirror.SIM_DONE, canmirror.SimDone(
                id=sim.id, op=sim.op if self.op is None else self.op, ok=self.ok,
                state=self.state, fault=self.fault,
                tec=self.tec, rec=self.rec, counters=dict(self.counters))))

    def read(self, count: int, timeout: float = WAIT_S) -> list[canmirror.Packet]:
        """The next `count` packets the bridge writes, every block a whole packet."""
        with self._arrived:
            if not self._arrived.wait_for(lambda: len(self.packets) - self.taken >= count,
                                          timeout):
                pytest.fail(f"the guest got {len(self.packets) - self.taken} of {count} packets")
            new = self.packets[self.taken:self.taken + count]
            self.taken += count
        for item in new:
            assert isinstance(item, canmirror.Packet), f"a broken packet: {item}"
        return new

    def close(self) -> None:
        self._closing.set()
        self._thread.join(WAIT_S)
        super().close()


@pytest.fixture
def rig(ports, workdir):
    """rig(rcvbuf=None, guest=FakeGuest, **options) -> (bridge, guest, tester): a bridge on the
    test's bus (slot 0) made with `options` (Bridge's sim_port, fault), a fake guest of class
    `guest` connected to it and a tester on the bus (slot 1). Everything is closed at the
    end."""
    opened = []

    def _make(rcvbuf: int | None = None, guest: type[FakeGuest] | None = None, **options):
        bridge = Bridge(f"udp:{ports.bus}", workdir, **options)
        opened.append(bridge.close)
        tester = UdpBus(ports.bus)
        opened.append(tester.shutdown)
        guest = (guest or FakeGuest)(bridge.port, rcvbuf)
        opened.append(guest.close)
        assert bridge.wait_connected(WAIT_S)
        return bridge, guest, tester

    yield _make
    for close in reversed(opened):
        close()


def send_paced(bridge: Bridge, tester: UdpBus, numbers: range) -> None:
    """Send the numbered frames in bursts of BURST, each read by the bridge before the next."""
    expected = bridge.frames_in
    for start in range(numbers.start, numbers.stop, BURST):
        burst = range(start, min(start + BURST, numbers.stop))
        for number in burst:
            tester.send(numbered(number))
        expected += len(burst)
        wait_until(lambda: bridge.frames_in == expected, f"the bridge reads frame {burst[-1]}")


def fill_until_overflow(bridge: Bridge, tester: UdpBus, first: int) -> int:
    """Send numbered frames from `first` on, paced, until the guest queue has overflowed: the
    guest's socket buffers had filled, then the queue. Returns the next number."""
    number = first
    while bridge.transport_overflow == 0:
        send_paced(bridge, tester, range(number, number + BURST))
        number += BURST
        assert number - first < 100_000, "the queue never filled: is the guest still reading?"
    return number


def frames_in(packets: list[canmirror.Packet]) -> list[int]:
    numbers = []
    for packet in packets:
        assert packet.type == canmirror.FRAME_IN, packet
        numbers.append(number_of(packet.value))
    return numbers


# ------------------------------------------------------------------------------ guest -> bus


def test_the_guests_frames_reach_the_bus_from_the_bridges_slot_byte_exact(rig, ports):
    bridge, guest, tester = rig()
    observer = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    observer.bind((LOOPBACK, ports.bus + 2))      # a third slot, read raw
    observer.settimeout(WAIT_S)
    try:
        frames = [numbered(1),
                  can.Message(arbitration_id=0x1ABCDEF0, is_extended_id=True, data=b"\xff" * 8),
                  can.Message(arbitration_id=0x7FF, is_extended_id=False, is_remote_frame=True,
                              dlc=3),
                  can.Message(arbitration_id=0x000, is_extended_id=False, data=b"")]
        for frame in frames:
            guest.write(canmirror.encode_frame(frame))
        for frame in frames:
            datagram, source = observer.recvfrom(64)
            assert datagram == udpbus.encode(frame)
            assert source == (LOOPBACK, bridge.bus.port) and bridge.bus.slot == 0
            heard = tester.recv(WAIT_S)
            assert heard is not None and heard.equals(frame, timestamp_delta=None,
                                                      check_channel=False)
    finally:
        observer.close()
    # Counted once send() has returned, which is after the datagrams went out.
    wait_until(lambda: bridge.frames_out == len(frames), "the bridge counts the frames sent")
    # The node sends its frames whether or not it is synced: the bus is the bus.
    assert not bridge.synced and bridge.link_bad == 0


# ------------------------------------------------------------------------------ bus -> guest


def test_frames_from_the_bus_before_the_first_sync_are_dropped(rig):
    bridge, guest, tester = rig()
    for number in range(5):
        tester.send(numbered(number))
    wait_until(lambda: bridge.frames_in == 5, "the bridge reads 5 frames")
    assert bridge.dropped_offline == 5 and bridge.frames_in_synced == 0

    guest.online(0xA5A5_0001)
    # Had any of the 5 been queued, it would come before the SYNC.
    assert guest.read(1)[0].value == canmirror.Sync(0xA5A5_0001)
    for number in range(10, 13):
        tester.send(numbered(number))
    assert frames_in(guest.read(3)) == [10, 11, 12]
    # The writer counts a packet once send() has returned, which can be after the guest read it.
    wait_until(lambda: bridge.frames_to_guest == 3, "the writer counts the frames written")
    counters = bridge.counters()
    assert (counters["frames_in"], counters["frames_in_synced"], counters["frames_to_guest"],
            counters["dropped_offline"]) == (8, 3, 3, 5)
    assert (counters["onlines"], counters["starts"], counters["syncs"]) == (1, 1, 1)


def test_the_first_online_of_a_new_nonce_empties_the_queue_before_its_sync(rig):
    bridge, guest, tester = rig()
    guest.online(1)
    guest.read_until_sync(1)
    wait_until(lambda: bridge.syncs == 1, "the writer counts the first SYNC")
    held = HeldWriter(bridge, split=0)
    queued = 10
    try:
        tester.send(numbered(0))
        assert held.holding.wait(WAIT_S), "the writer takes frame 0"
        # The writer waits with frame 0, so frames 1..10 stay in the queue: a guest that
        # reads slower than the bus sends, at the moment the node is reset.
        send_paced(bridge, tester, range(1, 1 + queued))
        assert bridge.queued_frames() == queued
        guest.online(2)                   # the node was reset
        wait_until(lambda: bridge.onlines == 2, "the bridge reads the second ONLINE")
    finally:
        held.release()
    # Frame 0, which the writer had taken, reaches the stream before the SYNC (where the node's
    # gate discards it); the 10 still queued for the old start never reach the stream.
    got = guest.read(2)
    assert frames_in(got[:1]) == [0] and got[1].value == canmirror.Sync(2)
    fresh = range(100, 105)
    for number in fresh:
        tester.send(numbered(number))
    # Nothing of the old start follows the new SYNC: the frames after it are the fresh ones.
    assert frames_in(guest.read(len(fresh))) == list(fresh)
    wait_until(lambda: bridge.frames_to_guest == 1 + len(fresh),
               "the writer counts the frames written")
    counters = bridge.counters()
    assert counters["dropped_offline"] == queued and counters["transport_overflow"] == 0
    assert counters["frames_in_synced"] == 1 + queued + len(fresh)
    assert (counters["onlines"], counters["starts"], counters["syncs"]) == (2, 2, 2)
    assert bridge.queued_frames() == 0 and len(guest.packets) == guest.taken


def test_a_repeated_online_of_the_same_nonce_gets_a_sync_and_nothing_else(rig):
    bridge, guest, tester = rig(rcvbuf=SMALL_RCVBUF)
    guest.online(7)
    guest.read_until_sync(7)
    sent = fill_until_overflow(bridge, tester, 0)

    # The node repeats its ONLINE while the SYNC it is waiting for is behind a backlog.
    guest.online(7)
    wait_until(lambda: bridge.onlines == 2, "the bridge reads the repeated ONLINE")
    delivered = sent - bridge.transport_overflow
    got = guest.read(delivered + 1)
    # The queue was not emptied: every frame that fit is delivered, then the second SYNC.
    numbers = frames_in(got[:-1])
    assert numbers == sorted(numbers) and len(set(numbers)) == delivered
    assert got[-1].value == canmirror.Sync(7)
    wait_until(lambda: bridge.syncs == 2, "the writer counts the second SYNC")
    counters = bridge.counters()
    assert counters["dropped_offline"] == 0
    assert (counters["onlines"], counters["starts"], counters["syncs"]) == (2, 1, 2)
    assert counters["frames_to_guest"] == delivered


def test_a_nonce_answered_before_but_not_last_is_a_new_start(rig):
    bridge, guest, tester = rig()
    guest.online(1)
    guest.read_until_sync(1)
    guest.online(2)
    guest.read_until_sync(2)
    wait_until(lambda: bridge.syncs == 2, "the writer counts the second SYNC")
    held = HeldWriter(bridge, split=0)
    queued = 10
    try:
        tester.send(numbered(0))
        assert held.holding.wait(WAIT_S), "the writer takes frame 0"
        # The writer waits with frame 0, so frames 1..10 stay in the queue.
        send_paced(bridge, tester, range(1, 1 + queued))
        assert bridge.queued_frames() == queued
        # The node starts again, and its new nonce happens to be the first one's: the bridge
        # keys on the nonce it last answered, so this is a new start and empties the queue.
        guest.online(1)
        wait_until(lambda: bridge.onlines == 3, "the bridge reads the third ONLINE")
    finally:
        held.release()
    got = guest.read(2)
    assert frames_in(got[:1]) == [0] and got[1].value == canmirror.Sync(1)
    wait_until(lambda: bridge.syncs == 3, "the writer counts the third SYNC")
    counters = bridge.counters()
    assert (counters["onlines"], counters["starts"], counters["syncs"]) == (3, 3, 3)
    assert counters["dropped_offline"] == queued and counters["frames_to_guest"] == 1
    assert bridge.queued_frames() == 0 and len(guest.packets) == guest.taken


def test_a_slow_guest_loses_frames_only_where_the_queue_overflows(rig):
    bridge, guest, tester = rig(rcvbuf=SMALL_RCVBUF)
    guest.online(0x5EED)
    guest.read_until_sync(0x5EED)
    # The guest stops reading. 2,500 frames are more than the socket buffers and the queue
    # hold together: the kernel took about a thousand FRAME_INs with this receive buffer
    # (Linux 6.6), against a worst case of (32 KiB + 8 KiB) / 20 B = 2,048. A host that takes
    # more gets more frames, until the queue has overflowed.
    total = 2500
    send_paced(bridge, tester, range(total))
    if bridge.transport_overflow == 0:
        total = fill_until_overflow(bridge, tester, total)
    counters = bridge.counters()
    # The bus reader never waited for the guest. Paced as they are, the frames could not
    # overflow the bridge's bus socket in any case (that counter has a test of its own).
    assert counters["bus_rx_overflow"] == 0
    assert counters["transport_overflow"] > 0
    assert counters["guest_queue_high_water"] == GUEST_QUEUE_FRAMES
    assert counters["frames_in_synced"] == total
    # What the kernel took is bounded by the bridge's send buffer and the guest's receive
    # buffer, both as asked for and doubled by Linux: the worst case above. Twice that is a
    # margin for the host, not a measurement; a kernel left to grow the send buffer took
    # 61,101 frames here (Linux 6.6).
    worst_case = (2 * canbridge.SEND_BUFFER_BYTES + 2 * SMALL_RCVBUF) // FRAME_IN_BYTES
    assert counters["frames_to_guest"] <= 2 * worst_case

    # The guest reads again and gets every frame that was not dropped, in the order sent.
    delivered = total - counters["transport_overflow"]
    numbers = frames_in(guest.read(delivered))
    assert numbers == sorted(numbers) and len(set(numbers)) == delivered
    # Nothing was lost before the queue filled: the first frames came through unbroken. (Which
    # frame a full queue drops, the arriving one, has a test of its own.)
    unbroken = next((i for i, n in enumerate(numbers) if n != i), len(numbers))
    assert unbroken >= GUEST_QUEUE_FRAMES
    wait_until(lambda: bridge.frames_to_guest == delivered, "the writer has written them all")
    assert bridge.queued_frames() == 0 and len(guest.packets) == guest.taken


def test_a_full_queue_drops_the_frame_that_arrives(rig):
    bridge, guest, tester = rig()
    guest.online(4)
    guest.read_until_sync(4)
    wait_until(lambda: bridge.syncs == 1, "the writer counts the SYNC")
    held = HeldWriter(bridge, split=0)
    extra = 10
    try:
        tester.send(numbered(0))
        assert held.holding.wait(WAIT_S), "the writer takes frame 0"
        # The writer waits with frame 0: the queue fills with 1..512, and 513.. find it full.
        send_paced(bridge, tester, range(1, 1 + GUEST_QUEUE_FRAMES + extra))
        assert bridge.queued_frames() == GUEST_QUEUE_FRAMES
        assert bridge.transport_overflow == extra
    finally:
        held.release()
    # As a socket that overflows does: the frames that came last are the ones lost.
    assert frames_in(guest.read(1 + GUEST_QUEUE_FRAMES)) == list(range(1 + GUEST_QUEUE_FRAMES))
    wait_until(lambda: bridge.frames_to_guest == 1 + GUEST_QUEUE_FRAMES,
               "the writer counts the frames written")


def test_frames_the_bridges_bus_socket_loses_are_counted_in_bus_rx_overflow(rig):
    bridge, guest, tester = rig()
    sent = 0
    # Holding the bridge's lock stops its bus reader at the next frame it reads; the frames
    # behind it fill the bridge's bus socket, until the kernel drops them.
    with bridge._lock:
        while bus_module.receive_overflow(bridge.bus) < 10:
            tester.send(numbered(sent))
            sent += 1
            assert sent < 100_000, "the bridge's bus socket never overflowed"
    # The kernel's drop counter is exact: every frame was read or dropped.
    wait_until(lambda: bridge.frames_in + bus_module.receive_overflow(bridge.bus) == sent,
               "the bridge reads every frame its socket kept")
    counters = bridge.counters()
    assert counters["bus_rx_overflow"] == bus_module.receive_overflow(bridge.bus) >= 10
    assert counters["frames_in"] + counters["bus_rx_overflow"] == sent


def test_a_sync_is_never_written_into_a_frame_in(rig):
    bridge, guest, tester = rig()
    guest.online(3)
    guest.read_until_sync(3)
    wait_until(lambda: bridge.syncs == 1, "the writer counts the SYNC")
    held = HeldWriter(bridge, split=5)
    try:
        tester.send(numbered(1))
        assert held.holding.wait(WAIT_S), "the writer has written part of the FRAME_IN"
        guest.online(3)                    # the node repeats its ONLINE meanwhile
        wait_until(lambda: bridge.onlines == 2, "the bridge reads the repeated ONLINE")
    finally:
        held.release()
    # The SYNC follows the whole FRAME_IN (FakeGuest.read fails on a broken packet).
    got = guest.read(2)
    assert frames_in(got[:1]) == [1] and got[1].value == canmirror.Sync(3)
    assert guest.decoder.bad == 0


def test_frames_streaming_to_the_guest_and_repeated_onlines_keep_every_packet_whole(rig):
    bridge, guest, tester = rig()
    guest.online(3)
    guest.read_until_sync(3)
    # The guest keeps reading while frames stream to it and it repeats its ONLINE: the SYNCs
    # are written between whole FRAME_INs (FakeGuest.read fails on a broken packet).
    total, repeats = 600, 0
    got: list[canmirror.Packet] = []
    for start in range(0, total, BURST):
        for number in range(start, start + BURST):
            tester.send(numbered(number))
        guest.online(3)
        repeats += 1
        got += guest.read(BURST + 1)
    syncs = [packet for packet in got if packet.type == canmirror.SYNC]
    assert len(syncs) == repeats and {packet.value.nonce for packet in syncs} == {3}
    assert frames_in([packet for packet in got if packet.type != canmirror.SYNC]) == list(
        range(total))
    assert guest.decoder.bad == 0


def test_an_online_of_another_link_version_is_not_answered(rig):
    bridge, guest, tester = rig()
    guest.online(0x1111, version=canmirror.LINK_VERSION + 1)
    wait_until(lambda: bridge.onlines == 1, "the bridge reads the ONLINE")
    assert bridge.wrong_version == 1 and not bridge.synced
    guest.online(0x2222)
    # The first packet the guest ever gets answers the second ONLINE.
    assert guest.read(1)[0].value == canmirror.Sync(0x2222)
    assert bridge.nonce == 0x2222 and bridge.starts == 1


# ------------------------------------------------------------------------ simulation control

#: can.status keys of a host node that a node on the M3 has no counterpart of (module text of
#: fcn_tools.canbridge): its pacing, its lags, its tick, its own transport's failures.
HOST_ONLY_KEYS = frozenset({
    "busy_ns", "elapsed_ns", "pacing_lag_max_ns", "pacing_lag_mean_ns", "transport_tx_failed",
    "transport_rx_failed", "wakeup_lag_max_ns", "wakeup_lag_mean_ns", "rx_lag_max_ns",
    "rx_lag_mean_ns", "ticks_dropped"})
#: can.status keys of the node on the M3 alone: its link's counters.
TARGET_ONLY_KEYS = ("link_bad", "rx_before_sync")
#: Requests the bridge refuses with the host node's own words (posix_sim.c, posix_can.c).
REFUSED = ("can.fault open", "can.inject tx 0", "can.inject up 3", "can.inject tx",
           "can.bogus", "bogus")


def sim_of(packet: canmirror.Packet) -> tuple[int, int]:
    """(op, arg) of a SIM the guest got; its id is the bridge's business."""
    assert packet.type == canmirror.SIM, packet
    return packet.value.op, packet.value.arg


def ask(port: int, request: bytes) -> str:
    """The answer of the sim port at `port` to one raw datagram."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.settimeout(WAIT_S)
        client.sendto(request, (LOOPBACK, port))
        return client.recv(2048).decode()


def host_answers(port: int) -> tuple[dict[str, str], list[str]]:
    """A host node's can.status (keys in its order) and its answers to requests_refused(),
    once its sim port serves."""
    deadline = time.monotonic() + WAIT_S
    with SimControl(port) as sim:
        while True:
            try:
                status = sim.request("can.status")
                break
            except SimError:
                assert time.monotonic() < deadline, "the host node never answered can.status"
    return status, [ask(port, request) for request in requests_refused()]


def requests_refused() -> list[bytes]:
    """REFUSED, a count in a byte that is no ASCII digit (Latin-1's superscript two, which
    str.isdigit() takes), a request without a command and one whose token is too long."""
    return ([f"r{n} {command}".encode() for n, command in enumerate(REFUSED)]
            + [b"r9 can.inject tx \xb2", b"lonely", b"t" * 32 + b" ping"])


def test_can_status_answers_with_the_host_nodes_keys_from_the_guests_sim_done(
        rig, start_node, ports, monkeypatch):
    # A host node on the test's sim port, for its answers; the bridge serves on a spare port
    # of the test's block (fcn_tools.ports: the bus, the sim port, two spare, the claim).
    node = start_node()
    host_status, host_refusals = host_answers(ports.sim)
    # Stopped before the bridge joins the bus, whose frames it would count.
    assert node.stop() == EXIT_OK
    bridge_port = ports.sim + 1
    bridge, guest, tester = rig(guest=SimGuest, sim_port=bridge_port)
    guest.online(1)
    guest.read_until_sync(1)
    # The guest's controller, each value a different number, so that a key read from the
    # wrong field shows.
    guest.state, guest.tec, guest.rec, guest.fault = 1, 7, 9, 3
    for value, name in enumerate(canmirror.SIM_DONE_COUNTERS, start=101):
        guest.counters[name] = value
    # The bridge's own transport: 2 frames out, 3 in, 1 datagram that is no frame of the bus
    # (from a port outside it); then, through seams (each has a test of its own, against
    # real sockets or a virtual bus), 6 frames no FRAME_IN carries, 4 frames lost in the
    # guest queue and 5 in the bridge's bus socket.
    for number in range(2):
        guest.write(canmirror.encode_frame(numbered(number)))
    for number in range(3):
        tester.send(numbered(number))
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stranger:
        stranger.sendto(udpbus.encode(numbered(9)), (LOOPBACK, bridge.bus.port))
    wait_until(lambda: (bridge.frames_out, bridge.frames_in, bridge.bus.rx_malformed)
               == (2, 3, 1), "the bridge counts its transport")
    with bridge._lock:
        bridge.frames_in += 6              # as the bus reader counts a refused frame
        bridge.bus_rx_refused = 6
        bridge.transport_overflow = 4
    monkeypatch.setattr(bus_module, "receive_overflow", lambda bus: 5)

    assert frames_in(guest.read(3)) == [0, 1, 2]
    with SimControl(bridge_port, timeout=SIM_TIMEOUT_S) as sim:
        status = sim.request("can.status")
        assert sim.can_status()["state"] == "passive"
    bridge_refusals = [ask(bridge_port, request) for request in requests_refused()]

    # The host's keys in the host's order, less those the M3 has no counterpart of, then the
    # target's own.
    common = [key for key in host_status if key not in HOST_ONLY_KEYS]
    assert set(HOST_ONLY_KEYS) <= set(host_status)
    assert list(status) == common + list(TARGET_ONLY_KEYS)
    counts = dict(zip(canmirror.SIM_DONE_COUNTERS, range(101, 113), strict=True))
    assert status == {
        "state": "passive", "tec": "7", "rec": "9", "fault": "noack",
        "tx": str(counts["tx_frames"]), "tx_failed": str(counts["tx_attempts_failed"]),
        "tx_aborted": str(counts["tx_aborted"]), "rx": str(counts["rx_frames"]),
        "rx_errors": str(counts["rx_errors"]), "rx_lost_fault": str(counts["rx_lost_fault"]),
        "wire_overruns": str(counts["wire_overruns"]), "bus_off": str(counts["bus_off_events"]),
        "late_resyncs": str(counts["late_resyncs"]),
        "rx_fifo_overruns": str(counts["rx_fifo_overruns"]),
        # A frame is in one of transport_rx and transport_malformed, as on the host; frames
        # lost on either side of the bridge are in transport_overflow.
        "transport_tx": "2", "transport_rx": "3", "transport_malformed": str(6 + 1),
        "transport_overflow": str(4 + 5),
        "link_bad": str(counts["link_bad"]), "rx_before_sync": str(counts["rx_before_sync"])}
    # The bridge's own link_bad, a counter of the same name, is not the one answered.
    assert bridge.link_bad == 0
    # A request either side refuses is refused in the same words.
    assert bridge_refusals == host_refusals
    # Each can.status is one SIM, and nothing else went to the guest.
    assert [sim_of(packet) for packet in guest.read(2)] == [(canmirror.SIM_STATUS, 0)] * 2
    assert bridge.counters()["sim_requests"] == 2 + len(requests_refused())


def test_ping_answers_the_bridges_pid_only_while_the_guest_is_synced(rig, ports):
    bridge, guest, tester = rig(guest=SimGuest, sim_port=ports.sim)
    with SimControl(ports.sim, timeout=SIM_TIMEOUT_S) as sim:
        with pytest.raises(SimError, match="'ping' failed: offline"):
            sim.ping()
        guest.online(1)
        guest.read_until_sync(1)
        assert sim.ping() == os.getpid()
        guest.close()                      # QEMU ends: the guest is gone
        # What ping looks at (a seam): guest_end is set a few statements earlier.
        wait_until(bridge._guest_closed.is_set, "the bridge sees the connection end")
        assert bridge.guest_end == "closed"
        with pytest.raises(SimError, match="'ping' failed: offline"):
            sim.ping()
    assert bridge.counters()["sims"] == 0


def test_can_inject_is_forwarded_once_and_answered_from_its_sim_done(rig, ports):
    bridge, guest, tester = rig(guest=SimGuest, sim_port=ports.sim)
    with SimControl(ports.sim, timeout=SIM_TIMEOUT_S) as sim:
        # Not synced: refused, and nothing is kept for later.
        with pytest.raises(SimError, match="offline"):
            sim.can_inject("tx", 5)
        guest.online(1)
        guest.read_until_sync(1)
        assert sim.can_inject("tx", 5) == {"tx_errors": "5"}
        assert sim.can_inject("rx", 3) == {"rx_errors": "3"}
        assert [sim_of(packet) for packet in guest.read(2)] == [
            (canmirror.SIM_INJECT_TX, 5), (canmirror.SIM_INJECT_RX, 3)]
    # A guest that does not answer: the client waits its whole time and gives up, and the
    # guest got the injection once all the same.
    guest.answer = False
    with SimControl(ports.sim, timeout=0.2) as sim:
        with pytest.raises(SimError, match="no reply to 'can.inject tx 32'"):
            sim.can_inject("tx", 32)
    assert [sim_of(packet) for packet in guest.read(1)] == [(canmirror.SIM_INJECT_TX, 32)]
    # Another frame shows that nothing else followed it to the guest.
    tester.send(numbered(1))
    assert frames_in(guest.read(1)) == [1]
    counters = bridge.counters()
    assert (counters["sim_requests"], counters["sims"], counters["sim_done"]) == (4, 3, 2)


def test_a_held_fault_is_applied_once_per_start_behind_its_sync(rig, ports):
    bridge, guest, tester = rig(guest=SimGuest, sim_port=ports.sim)
    noack = (canmirror.SIM_FAULT, canbridge.FAULTS.index("noack"))
    with SimControl(ports.sim, timeout=SIM_TIMEOUT_S) as sim:
        # Not synced yet: held, and applied once the guest is.
        assert sim.can_fault("noack") == {"fault": "noack", "applied": "at_sync"}
        assert bridge.fault == "noack" and bridge.sims == 0

        guest.online(1)
        first = guest.read(2)
        assert first[0].value == canmirror.Sync(1) and sim_of(first[1]) == noack
        for start in (1, 2):
            if start == 2:                   # the node is reset: a new nonce
                guest.online(2)
                got = guest.read(2)
                assert got[0].value == canmirror.Sync(2) and sim_of(got[1]) == noack
            # A repeated ONLINE of the start gets its SYNC and nothing else: a frame sent once
            # the guest has the SYNC is the next packet.
            guest.online(start)
            assert guest.read(1)[0].value == canmirror.Sync(start)
            tester.send(numbered(start))
            assert frames_in(guest.read(1)) == [start]

        # Synced: forwarded at once and answered from the SIM_DONE; none is not applied again.
        assert sim.can_fault("none") == {"fault": "none", "applied": "now"}
        assert sim_of(guest.read(1)[0]) == (canmirror.SIM_FAULT, 0)
        guest.online(3)
        assert guest.read(1)[0].value == canmirror.Sync(3)
        tester.send(numbered(3))
        assert frames_in(guest.read(1)) == [3]
    wait_until(lambda: bridge.syncs == 5, "the writer counts the SYNCs")
    counters = bridge.counters()
    assert (counters["starts"], counters["held_faults"], counters["sims"]) == (3, 2, 3)
    assert [(record.start, record.command, record.held, record.reply)
            for record in bridge.at_sync()] == [
        (1, "can.fault noack", True, {"fault": "noack", "applied": "now"}),
        (2, "can.fault noack", True, {"fault": "noack", "applied": "now"})]


def test_a_fault_given_to_the_bridge_is_held_from_the_first_start(rig):
    bridge, guest, tester = rig(guest=SimGuest, fault="short")
    guest.online(1)
    got = guest.read(2)
    assert got[0].value == canmirror.Sync(1)
    assert sim_of(got[1]) == (canmirror.SIM_FAULT, canbridge.FAULTS.index("short"))
    wait_until(lambda: bridge.at_sync()[0].reply is not None, "the guest answers the fault")
    assert bridge.at_sync() == [AtSync(1, "can.fault short", True,
                                       {"fault": "short", "applied": "now"})]
    with pytest.raises(ValueError, match="unknown fault 'open'"):
        Bridge("udp:1", ".", fault="open")


def test_armed_commands_go_once_behind_the_sync_and_the_held_fault_of_their_start(rig):
    bridge, guest, tester = rig(guest=SimGuest, fault="short")
    bridge.arm_on_sync(2, ["can.inject tx 32", "can.status"])
    bridge.arm_on_sync(2, ["can.fault noack"])         # after those armed before
    short = (canmirror.SIM_FAULT, canbridge.FAULTS.index("short"))
    noack = (canmirror.SIM_FAULT, canbridge.FAULTS.index("noack"))

    guest.online(1)
    got = guest.read(2)
    assert got[0].value == canmirror.Sync(1) and sim_of(got[1]) == short
    guest.online(2)
    got = guest.read(5)
    assert got[0].value == canmirror.Sync(2)
    assert [sim_of(packet) for packet in got[1:]] == [
        short, (canmirror.SIM_INJECT_TX, 32), (canmirror.SIM_STATUS, 0), noack]
    # A repeat of start 2 runs none of them again.
    guest.online(2)
    assert guest.read(1)[0].value == canmirror.Sync(2)
    tester.send(numbered(2))
    assert frames_in(guest.read(1)) == [2]
    # The armed fault is held from then on, and goes to start 3 alone.
    guest.online(3)
    got = guest.read(2)
    assert got[0].value == canmirror.Sync(3) and sim_of(got[1]) == noack
    tester.send(numbered(3))
    assert frames_in(guest.read(1)) == [3]

    wait_until(lambda: all(record.reply is not None for record in bridge.at_sync()),
               "the guest answers every command sent at a SYNC")
    records = bridge.at_sync()
    assert [(record.start, record.command, record.held) for record in records] == [
        (1, "can.fault short", True), (2, "can.fault short", True),
        (2, "can.inject tx 32", False), (2, "can.status", False),
        (2, "can.fault noack", False), (3, "can.fault noack", True)]
    assert records[2].reply == {"tx_errors": "32"} and records[3].reply["state"] == "active"
    assert all(record.error is None for record in records)
    counters = bridge.counters()
    assert (counters["armed"], counters["held_faults"], counters["sim_done"]) == (3, 3, 6)
    assert bridge.fault == "noack"


def test_arm_on_sync_refuses_a_start_that_has_come_and_a_command_for_no_guest(rig):
    bridge, guest, tester = rig(guest=SimGuest)
    for start in (0, -1, True, "1"):
        with pytest.raises(ValueError, match="numbered from 1"):
            bridge.arm_on_sync(start, ["can.status"])
    for command in ("ping", "can.trace", "can.inject tx 0", "can.inject tx ²",
                    "can.fault open", "flash.cut 1"):
        with pytest.raises(ValueError, match=f"cannot arm '{command}'"):
            bridge.arm_on_sync(1, ["can.status", command])
    guest.online(1)
    guest.read_until_sync(1)
    wait_until(lambda: bridge.starts == 1, "the bridge counts the start")
    with pytest.raises(ValueError, match="start 1 has come already"):
        bridge.arm_on_sync(1, ["can.status"])
    # Nothing that was refused was armed: start 2 sends nothing behind its SYNC.
    guest.online(2)
    assert guest.read(1)[0].value == canmirror.Sync(2)
    tester.send(numbered(2))
    assert frames_in(guest.read(1)) == [2]
    assert bridge.at_sync() == [] and bridge.armed == 0


def test_the_sim_port_refuses_what_the_target_has_not(rig, ports):
    bridge, guest, tester = rig(guest=SimGuest, sim_port=ports.sim)
    guest.online(1)
    guest.read_until_sync(1)
    assert ask(ports.sim, b"t1 can.trace") == "t1 err not on the target"
    assert ask(ports.sim, b"t2 sensor.status\r\n") == "t2 err unknown command 'sensor.status'"
    # None of them reached the guest: the next packet is a frame.
    tester.send(numbered(1))
    assert frames_in(guest.read(1)) == [1]


def test_a_sim_the_guest_refuses_or_never_answers_is_answered_with_an_error(
        rig, ports, monkeypatch):
    bridge, guest, tester = rig(guest=SimGuest, sim_port=ports.sim)
    guest.online(1)
    guest.read_until_sync(1)
    with SimControl(ports.sim, timeout=SIM_TIMEOUT_S) as sim:
        guest.ok = 0
        with pytest.raises(SimError, match="'can.status' failed: the node refused it"):
            sim.can_status()
        # A SIM_DONE of another op answers the SIM of its id with an error, not as its op.
        guest.ok, guest.op = 1, canmirror.SIM_INJECT_RX
        with pytest.raises(SimError, match=("'can.status' failed: the node answered op "
                                            f"{canmirror.SIM_INJECT_RX} to op "
                                            f"{canmirror.SIM_STATUS}")):
            sim.can_status()
        # The deadline is taken when a SIM is queued: only the one below waits this little.
        monkeypatch.setattr(canbridge, "SIM_ANSWER_S", 0.5)
        guest.op, guest.answer = None, False
        with pytest.raises(SimError, match="'can.inject rx 2' failed: no answer from the node"):
            sim.can_inject("rx", 2)
    wait_until(lambda: bridge.sim_expired == 1, "the bridge counts the expired SIM")
    # A SIM_DONE nobody waits for (the expired one's, or anything else) is counted, not used.
    guest.write(canmirror.encode(canmirror.SIM_DONE, canmirror.SimDone(
        id=200, op=canmirror.SIM_STATUS, ok=1, state=0, fault=0, tec=0, rec=0)))
    wait_until(lambda: bridge.sim_unmatched == 1, "the bridge counts the unmatched SIM_DONE")
    assert (bridge.sim_done, bridge.sim_requests) == (2, 3)


def test_a_sim_sent_at_a_sync_expires_without_a_sim_port(rig, monkeypatch):
    # The SIMs the bridge sends behind a SYNC have no client; they expire all the same.
    monkeypatch.setattr(canbridge, "SIM_ANSWER_S", 0.5)
    bridge, guest, tester = rig(guest=SimGuest, fault="dominant")
    guest.answer = False
    guest.online(1)
    got = guest.read(2)
    assert sim_of(got[1]) == (canmirror.SIM_FAULT, canbridge.FAULTS.index("dominant"))
    wait_until(lambda: bridge.at_sync()[0].error is not None, "the held fault expires")
    assert bridge.at_sync() == [AtSync(1, "can.fault dominant", True, None,
                                       "no answer from the node within 0.5 s")]
    assert (bridge.sim_expired, bridge.sim_done) == (1, 0)


def test_a_new_start_answers_the_sims_the_old_one_left(rig, ports):
    bridge, guest, tester = rig(guest=SimGuest, sim_port=ports.sim)
    guest.online(1)
    guest.read_until_sync(1)
    guest.answer = False
    answers: dict[str, object] = {}

    def request(command: str) -> None:
        with SimControl(ports.sim, timeout=WAIT_S) as sim:
            try:
                answers[command] = sim.request(command, retries=0)
            except SimError as error:
                answers[command] = error

    threads = [threading.Thread(target=request, args=(command,), daemon=True)
               for command in ("can.status", "can.fault dominant")]
    for thread in threads:
        thread.start()
    guest.read(2)                            # both SIMs reached the old start, unanswered
    guest.online(2)                          # which was reset before it answered them
    for thread in threads:
        thread.join(WAIT_S)
    assert isinstance(answers["can.status"], SimError)
    assert "the node started again before it answered" in str(answers["can.status"])
    # The fault is the bus's: the new start gets it behind its SYNC.
    assert answers["can.fault dominant"] == {"fault": "dominant", "applied": "at_sync"}
    got = guest.read(2)
    assert got[0].value == canmirror.Sync(2)
    assert sim_of(got[1]) == (canmirror.SIM_FAULT, canbridge.FAULTS.index("dominant"))
    assert bridge.sim_done == 0 and bridge.sim_expired == 0


# ------------------------------------------------------------------ the file and the counters


def test_uart1_bin_holds_every_byte_the_guest_wrote_and_the_counters_are_written(rig, workdir):
    bridge, guest, tester = rig()
    corrupt = bytearray(canmirror.encode_frame(numbered(2)))
    corrupt[5] ^= 0x01
    sim_done = canmirror.SimDone(id=1, op=canmirror.SIM_STATUS, ok=1, state=0, fault=0, tec=0,
                                 rec=0)
    stream = (b"\x00"                                         # the leading delimiter: empty
              + canmirror.encode_online(9)
              + canmirror.encode_frame(numbered(1))
              + bytes(corrupt)                                # a CRC error: bad
              + canmirror.encode_sync(9)                      # the host's direction: bad
              + canmirror.encode(canmirror.SIM_DONE, sim_done)  # control
              + canmirror.encode_frame(numbered(3))[:10] + b"\x00"   # cut by a reset: bad
              + canmirror.encode_frame(numbered(4))
              + canmirror.encode_frame(numbered(5))[:7])      # cut by the power-off: pending
    for start in range(0, len(stream), 13):                   # in pieces, as a UART delivers
        guest.write(stream[start:start + 13])
    wait_until(lambda: bridge.guest_bytes == len(stream), "the bridge reads every byte")
    assert frames_in_order(tester, 2) == [1, 4]
    guest.close()
    counters = bridge.close()

    assert (workdir / "uart1.bin").read_bytes() == bytes(guest.sent) == stream
    assert json.loads((workdir / "canbridge.json").read_text()) == counters
    assert set(counters) == set(canbridge._COUNTERS)
    # control counts the ONLINE and the SIM_DONE, as canmirror's mirror of the file does.
    assert (counters["frames_out"], counters["link_bad"], counters["control"],
            counters["empty"], counters["onlines"]) == (2, 3, 2, 1, 1)
    mirror = canmirror.read_file(workdir / "uart1.bin")
    assert mirror.tail_bytes == 7 and len(mirror.control) == counters["control"]


def frames_in_order(tester: UdpBus, count: int) -> list[int]:
    numbers = []
    for _ in range(count):
        message = tester.recv(WAIT_S)
        assert message is not None, f"{len(numbers)} of {count} frames on the bus"
        numbers.append(number_of(message))
    return numbers


def test_close_takes_what_the_guest_wrote_before_its_end(rig, workdir):
    bridge, guest, tester = rig()
    count = 200
    packets = [canmirror.encode_frame(numbered(number)) for number in range(count)]
    closing = Closing(bridge)
    # Holding the bridge's lock stops the guest reader inside its first block, which is the
    # first packet alone: everything else the guest writes, and its end, wait unread in the
    # socket when close() begins, as when the harness kills QEMU and closes the bridge at once.
    with bridge._lock:
        guest.write(packets[0])
        wait_until(lambda: bridge.uart1_path.stat().st_size == len(packets[0]),
                   "the guest reader takes the first packet")
        for packet in packets[1:]:
            guest.write(packet)
        guest.close()
        closing.start()
        wait_until(bridge._stop.is_set, "close() begins")
    closing.join(WAIT_S)
    assert not closing.is_alive() and closing.error is None, closing.error
    assert bridge.uart1_path.read_bytes() == b"".join(packets)
    assert bridge.frames_out == count and bridge.guest_end == "closed"
    assert frames_in_order(tester, count) == list(range(count))


def test_a_guest_that_resets_the_connection_ends_it_as_reset(rig):
    bridge, guest, tester = rig()
    # A linger time of 0 makes close() reset the connection, as a QEMU killed with unread
    # bytes does.
    guest.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    guest.close()
    wait_until(lambda: bridge.guest_end != "", "the bridge sees the connection end")
    assert bridge.guest_end.startswith("reset: "), bridge.guest_end
    bridge.close()                           # the power-off is no error of the bridge


def test_a_bus_that_fails_is_counted_and_reported_by_close(rig):
    bridge, guest, tester = rig()
    bridge.bus.shutdown()                    # the bus fails under both of the bridge's sides
    guest.write(canmirror.encode_frame(numbered(1)))
    wait_until(lambda: bridge.bus_tx_failed == 1, "the bridge counts the frame it could not send")
    assert bridge.frames_out == 0
    # The bus reader finds the bus shut down at its next look (an error found once the bridge
    # is closing is none).
    wait_until(lambda: not bridge._threads[1].is_alive(), "the bus reader ends")
    with pytest.raises(BridgeError, match="reading the bus failed"):
        bridge.close()
    assert json.loads(bridge.counters_path.read_text())["bus_tx_failed"] == 1


def test_a_thread_of_the_bridge_that_fails_is_reported_by_close(rig):
    bridge, guest, tester = rig()
    bridge._uart1.close()                    # the guest reader's next write fails
    guest.online(1)
    wait_until(lambda: not bridge._threads[0].is_alive(), "the guest reader ends")
    with pytest.raises(BridgeError, match="canbridge-guest: ValueError"):
        bridge.close()


def test_a_thread_of_the_bridge_that_does_not_end_is_reported_by_close(rig, monkeypatch):
    bridge, guest, tester = rig()
    guest.online(1)
    guest.read_until_sync(1)
    wait_until(lambda: bridge.syncs == 1, "the writer counts the SYNC")
    held = HeldWriter(bridge, split=0)
    # A writer held inside a packet does not look at the bridge's stop: a thread stuck where no
    # POLL_S wait bounds it. close() waits this long for it, not JOIN_TIMEOUT_S.
    monkeypatch.setattr(canbridge, "JOIN_TIMEOUT_S", 0.2)
    try:
        tester.send(numbered(0))
        assert held.holding.wait(WAIT_S), "the writer takes frame 0"
        with pytest.raises(BridgeError, match="thread canbridge-writer did not end"):
            bridge.close()
    finally:
        held.release()
    # The counters are written and the connection closed even so.
    assert json.loads(bridge.counters_path.read_text())["syncs"] == 1
    assert bridge._guest.fileno() == -1


def test_a_frame_that_no_frame_in_can_carry_is_refused(monkeypatch, workdir):
    # The UDP bus carries classical frames only; a virtual bus of python-can carries the rest.
    channel = f"canbridge-test-{os.getpid()}"
    monkeypatch.setattr(canbridge.bus_module, "open_bus",
                        lambda spec: can.Bus(interface="virtual", channel=channel))
    other = can.Bus(interface="virtual", channel=channel)
    try:
        with Bridge("virtual", workdir) as bridge:
            guest = FakeGuest(bridge.port)
            try:
                guest.online(1)
                guest.read_until_sync(1)
                other.send(can.Message(arbitration_id=0x10, is_fd=True, data=bytes(12)))
                other.send(can.Message(arbitration_id=0x11, is_error_frame=True))
                other.send(numbered(5))
                assert frames_in(guest.read(1)) == [5]
            finally:
                guest.close()
            counters = bridge.counters()
    finally:
        other.shutdown()
    assert (counters["frames_in"], counters["bus_rx_refused"], counters["frames_in_synced"],
            counters["bus_rx_overflow"]) == (3, 2, 1, 0)


def test_a_pause_of_the_guest_is_recorded_as_a_silence_after_which_it_resumed(rig):
    bridge, guest, tester = rig()
    guest.online(1)
    wait_until(lambda: bridge.onlines == 1, "the bridge reads the first ONLINE")
    before = time.monotonic()
    time.sleep(1.0)
    guest.online(1)
    wait_until(lambda: bridge.onlines == 2, "the bridge reads the second ONLINE")
    after = time.monotonic()
    # Only what follows from the order of events: the bridge read the first ONLINE before
    # `before`, and the second, written 1 s after `before`, before `after`.
    silences = bridge.guest_silences(longer_than=0.3)
    assert len(silences) == 1
    begin, end = silences[0]
    assert begin <= before and before + 1.0 <= end <= after
    assert bridge.max_guest_silence_s == pytest.approx(end - begin)
    assert bridge.guest_silences(longer_than=end - begin) == []
    # A span overlapping the silence finds it, wherever the silence began or ended.
    middle = (begin + end) / 2
    assert bridge.guest_silences(start=middle, end=middle) == silences
    assert bridge.guest_silences(start=begin - 10, end=begin + 0.01) == silences
    assert bridge.guest_silences(start=after) == []
    assert bridge.guest_silences(end=begin) == []


def test_the_bridge_takes_one_connection_and_gives_qemu_its_arguments(rig):
    bridge, guest, tester = rig()
    # The arguments qemu.uart1_socket() makes for a TCP UART1, for the bridge's address: the
    # one the guest above connected to. What those arguments are is qemu.py's to test.
    assert bridge.chardev_args() == qemu.uart1_socket(bridge.port, LOOPBACK)
    with pytest.raises(ConnectionRefusedError):
        FakeGuest(bridge.port)
    # The connection keeps the send buffer the listener asked for (Linux reports it doubled),
    # which bounds what waits for the guest (module text), and sends each byte at once.
    connection = bridge._guest
    assert connection.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF) <= (
        2 * canbridge.SEND_BUFFER_BYTES)
    assert connection.getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY) != 0


def test_close_ends_a_bridge_whose_guest_never_connected(ports, workdir):
    bridge = Bridge(f"udp:{ports.bus}", workdir)
    assert not bridge.connected
    counters = bridge.close()
    assert counters["guest_bytes"] == 0 and (workdir / "uart1.bin").read_bytes() == b""
    assert bridge.close() == counters        # a second close changes nothing


def full_unix_socket() -> tuple[socket.socket, socket.socket]:
    """A connected AF_UNIX pair whose first socket is full and not writable. It stays so while
    the second reads nothing, on any host: unlike a TCP connection, no timer makes room."""
    writer, reader = socket.socketpair()
    writer.setblocking(False)
    with pytest.raises(BlockingIOError):
        while True:
            writer.send(bytes(4096))
    assert select.select([], [writer], [], 0)[1] == []
    return writer, reader


def test_a_write_that_waits_for_a_guest_that_does_not_read_ends_when_the_bridge_closes(
        monkeypatch, ports, workdir):
    bridge = Bridge(f"udp:{ports.bus}", workdir)
    writer, reader = full_unix_socket()
    waiting = threading.Event()
    real_select = select.select

    def watched_select(readable, writable, exceptional, timeout=None):
        if writer in writable:
            waiting.set()
        return real_select(readable, writable, exceptional, timeout)

    # The bridge's own select() only: the guest's socket here never becomes writable, so a
    # write that waited without looking at the bridge's stop would never end.
    monkeypatch.setattr(canbridge, "select", SimpleNamespace(select=watched_select))
    result: list[bool] = []
    thread = threading.Thread(
        target=lambda: result.append(bridge._write_whole(writer, canmirror.encode_sync(1))),
        daemon=True)
    try:
        thread.start()
        assert waiting.wait(WAIT_S), "the write waits for the guest"
        bridge._stop.set()                    # what close() does first
        thread.join(canbridge.JOIN_TIMEOUT_S)
        assert not thread.is_alive(), "the write did not end when the bridge closed"
        assert result == [False]
    finally:
        bridge.close()
        writer.close()
        reader.close()


class Trickle:
    """A guest's socket that takes at most 3 bytes per send(), as one that is nearly full
    does."""

    def __init__(self, sock: socket.socket) -> None:
        self.sock = sock
        self.sends = 0

    def fileno(self) -> int:
        return self.sock.fileno()

    def send(self, data) -> int:
        self.sends += 1
        return self.sock.send(bytes(data[:3]))


def test_a_packet_the_guest_takes_in_pieces_is_written_whole(ports, workdir):
    packet = canmirror.encode_frame_in(numbered(1))
    assert len(packet) == FRAME_IN_BYTES
    writer, reader = socket.socketpair()
    reader.settimeout(WAIT_S)
    try:
        with Bridge(f"udp:{ports.bus}", workdir) as bridge:
            trickle = Trickle(writer)
            assert bridge._write_whole(trickle, packet)
        assert trickle.sends == (len(packet) + 2) // 3
        got = b""
        while len(got) < len(packet):
            got += reader.recv(64)
        assert got == packet
    finally:
        writer.close()
        reader.close()


def test_close_ends_a_bridge_whose_guest_has_stopped_reading(rig):
    bridge, guest, tester = rig(rcvbuf=SMALL_RCVBUF)
    guest.online(1)
    guest.read_until_sync(1)
    fill_until_overflow(bridge, tester, 0)
    # Whether the writer is waiting for the guest at this moment depends on the host (the
    # kernel may have made room again); the write that waits has the test above. This one is
    # the whole bridge with real sockets: close() raises BridgeError if a thread did not end.
    bridge.close()


def test_the_command_line_bridges_until_sigterm_and_writes_its_counters(ports, workdir):
    env = {**os.environ, "PYTHONPATH": str(Path(canbridge.__file__).resolve().parents[1])}
    process = subprocess.Popen(
        [sys.executable, "-m", "fcn_tools.canbridge", "--can", f"udp:{ports.bus}",
         "--workdir", str(workdir), "--sim-port", str(ports.sim)],
        stdout=subprocess.PIPE, text=True, env=env)
    try:
        # The child prints one whole line and flushes it; select() bounds the wait for it.
        ready, _, _ = select.select([process.stdout], [], [], CLI_TIMEOUT_S)
        assert ready, f"no QEMU arguments within {CLI_TIMEOUT_S} s"
        line = process.stdout.readline().split()
        assert line[0] == "-chardev", line
        port = int(dict(item.split("=", 1) for item in line[1].split(",")[1:])["port"])
        assert line == qemu.uart1_socket(port), line
        guest = FakeGuest(port)
        try:
            guest.online(0xC0FFEE)
            assert guest.read(1)[0].value == canmirror.Sync(0xC0FFEE)
            # The sim port is the bridge's: ping answers the child's process id.
            with SimControl(ports.sim, timeout=SIM_TIMEOUT_S) as sim:
                assert sim.ping() == process.pid
        finally:
            guest.close()
        process.send_signal(signal.SIGTERM)
        out, _ = process.communicate(timeout=CLI_TIMEOUT_S)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert process.returncode == 0
    assert out.strip() == f"counters: {workdir / 'canbridge.json'}"
    counters = json.loads((workdir / "canbridge.json").read_text())
    assert (counters["onlines"], counters["syncs"], counters["link_bad"]) == (1, 1, 0)


def test_the_command_line_returns_1_when_the_bridge_fails(workdir, capsys):
    assert canbridge.main(["--can", "nonsense", "--workdir", str(workdir)]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("fcn_tools.canbridge: unknown bus 'nonsense'"), captured.err
    assert captured.out == ""


def test_a_sim_port_out_of_range_or_on_the_bus_is_refused(ports, workdir, capsys):
    # As the host node refuses its --sim-port (node_main.c): a sim socket in a slot of the bus
    # would take every frame sent on it.
    last = ports.bus + udpbus.SLOTS - 1
    for port, message in ((70000, "invalid sim port 70000"), (-1, "invalid sim port -1"),
                          (ports.bus, f"sim port {ports.bus} is one of the ports of the UDP bus"),
                          (last, f"sim port {last} is one of the ports of the UDP bus")):
        with pytest.raises(ValueError, match=message):
            Bridge(f"udp:{ports.bus}", workdir, sim_port=port)
    assert canbridge.main(["--can", f"udp:{ports.bus}", "--workdir", str(workdir),
                           "--sim-port", "70000"]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("fcn_tools.canbridge: invalid sim port 70000"), captured.err
    # The port right after the bus (the block's sim port) is no slot of it.
    assert ports.sim == last + 1
    with Bridge(f"udp:{ports.bus}", workdir, sim_port=ports.sim) as bridge:
        assert bridge.sim_port == ports.sim


def test_the_command_line_returns_1_when_the_bridge_fails_while_it_runs(
        monkeypatch, ports, workdir, capsys):
    real_chardev_args = Bridge.chardev_args

    def fail_then_stop(bridge: Bridge) -> list[str]:
        # Called inside main()'s `with Bridge(...)`, once its signal handlers are set: the bus
        # fails under the bridge, then the SIGTERM a user would send stops main() (handled in
        # this, the main, thread), so that close() finds the failure.
        bridge.bus.shutdown()
        wait_until(lambda: not bridge._threads[1].is_alive(), "the bus reader ends")
        signal.raise_signal(signal.SIGTERM)
        return real_chardev_args(bridge)

    monkeypatch.setattr(Bridge, "chardev_args", fail_then_stop)
    assert canbridge.main(["--can", f"udp:{ports.bus}", "--workdir", str(workdir)]) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith("fcn_tools.canbridge: reading the bus failed"), captured.err
    # QEMU's arguments were printed; the line that names the counters was not, but the
    # counters were written all the same.
    first_line, *rest = captured.out.splitlines()
    assert first_line.split()[0] == "-chardev" and rest == [], captured.out
    assert json.loads((workdir / "canbridge.json").read_text())["link_bad"] == 0
