# SPDX-License-Identifier: MIT
"""UART1's link on the Cortex-M3 node (platform/cm3/cm3_can.c): the epoch that opens it
(cm3_can.h, THE EPOCH) and its receive side (UART1_RX_Handler), which cuts the bytes the host
writes into cm3_link.h's packets, puts them through the epoch gate, counts them and hands the
frame of each FRAME_IN to the node's receive FIFO, where the CAN driver takes it.

The first two tests run node A on a bus through the bridge (TargetBoard.bridged(), conftest.py;
fcn_tools.canbridge). In the first the node's stream starts with a lone delimiter and ONLINE, the
bridge answers each ONLINE with SYNC, and the node is synced, having received nothing before it.
In the second the test is a tester on that bus: the node answers pings with pongs and UDS
requests over ISO-TP (fcn_tools.diag: udsoncan and can-isotp, the host's oracle), so reception,
ISO-TP and UDS run on the target. The test times 50 requests of 22 FD 00 one after another and
prints the round trips' minimum, median and maximum (also in round_trips.json of the run): a
figure of the harness on the host that runs it (QEMU without -icount, the link's bytes paced by
the host), never asserted, from which the flasher's --slow-link wait for a late answer is sized.

The others share one QEMU process of node A, adopted from lib/boot's factory state, with UART1 a
TCP client of the test's own listener (fcn_tools.qemu.uart1_socket(); no bridge): the test is the
host's end of the link. A thread reads what the node transmits into uart1.bin (so that its sends
never wait on the test) and decodes it as it comes. Once the node has sent ONLINE twice (the
start's and a repeat), the test writes stale packets, then SYNC with the node's nonce, and
waits until the node is synced. Each test then reads the node's counts (cm3_can.c's s_stats,
read out of the guest with QMP memsave, fcn_tools.cm3node.read_can_stats()) after waiting for
them to take its packets in, with the CPU stopped over QMP, and asserts them exactly: before
SYNC every block in rx_before_sync, after it every FRAME_IN in link_rx_packets and its frame in
rx_delivered, and every bad block, packet of the node's own direction or FRAME_IN that holds no
frame of the bus in link_bad, nothing twice and nothing more; the driver's ISR called for the
frames (rx_irqs) at least once and at most once per frame. The frames delivered go to the
application as from a bus; one of them is a ping, answered with a pong that the reader takes.

QEMU runs without -icount: no time here is a figure, and a wait is for an outcome, with a
timeout far above what it needs. The console, uart1.bin and QEMU's log are in the artifacts
directory, test_link_cm3/ (the bridged run's in the test's own work directory).
"""
from __future__ import annotations

import json
import os
import re
import socket
import statistics
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import can
import pytest

from fcn_tools import bus as bus_module
from fcn_tools import canbridge, canmirror, cm3node, diag, elf, qemu
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format

pytestmark = [pytest.mark.target, pytest.mark.timeout(300)]

#: How long a wait for the node's start or for its counts may take: far above what it needs
#: (a few seconds for 500 packets on a laptop); never a figure.
WAIT_S = 90.0
#: The node's line after cm3_can_start(), whose receiver is on from then (node_main_cm3.c).
STARTED = r"I main: scheduler starting"
#: The node's line once a second (app.c).
ALIVE = r"I app: alive: \d+ s, "
#: FRAME_IN packets the first case writes, in one go (10,000 B, which the socket holds whole):
#: QEMU hands the node one byte per DATA read, so the interrupt runs many times and the node's
#: reads pace the rest.
FRAMES = 500
#: FRAME_IN packets written before the SYNC, which the gate must drop.
STALE_FRAMES = 20
#: 22 FD 00 requests timed one after another over the bus: enough for a distribution of the
#: link's round trip on the host that runs the test, which is printed and never asserted.
POLLS = 50
#: How long the tester waits for a pong: far above what it needs (milliseconds); never a figure.
#: Shorter than WAIT_S, so that a node that receives nothing fails the test well within its
#: timeout. A UDS request waits for udsoncan's P2client, fcn_tools.diag's 1 s.
ANSWER_S = 10.0

_BOOT_START = re.compile(r"I boot: fcn_boot \S+ starting: reset cause (\w+)")
_NODE_START = re.compile(r"I main: fcn_node \S+ starting")


class Uart1Reader:
    """What the node transmits, read off the host's end of UART1 in a thread of its own until
    the connection ends: every byte into `path` and `data`, and the nonces of its ONLINEs as
    they come (canmirror.StreamDecoder, the node's direction)."""

    def __init__(self, link: socket.socket, path: Path) -> None:
        self.data = bytearray()
        self.onlines: list[int] = []
        self._link = link
        self._path = path
        self._decoder = canmirror.StreamDecoder(canmirror.NODE_TO_HOST)
        self._changed = threading.Condition()
        self._thread = threading.Thread(target=self._read, daemon=True)
        self._thread.start()

    def _read(self) -> None:
        with self._path.open("wb") as out:
            while True:
                try:
                    data = self._link.recv(65536)
                except OSError:
                    return
                if not data:
                    return
                out.write(data)
                with self._changed:
                    self.data += data
                    self.onlines += [item.value.nonce for item in self._decoder.feed(data)
                                     if isinstance(item, canmirror.Packet)
                                     and item.type == canmirror.ONLINE]
                    self._changed.notify_all()

    def wait_onlines(self, count: int, timeout: float) -> list[int]:
        """The nonces of the ONLINEs read so far, once there are `count` (or `timeout` ran
        out)."""
        with self._changed:
            self._changed.wait_for(lambda: len(self.onlines) >= count, timeout)
            return list(self.onlines)

    def join(self) -> None:
        self._thread.join(timeout=10)


@dataclass
class Node:
    """Node A running in QEMU, the host's end of its UART1 and the ELF it runs; the nonce of its
    start, and its counts in the stopped guest once the SYNC had opened the gate."""
    board: qemu.Board
    link: socket.socket
    image: elf.ElfFile
    work: Path
    uart1: Uart1Reader
    nonce: int
    at_sync: dict[str, int]

    def counts(self) -> dict[str, int]:
        return cm3node.read_can_stats(self.board, self.image, self.work / "stats.bin")


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _stale() -> bytes:
    """What the test writes before the SYNC: what a host may have written for an earlier start
    of the node. STALE_FRAMES FRAME_INs, a SYNC with another nonce (the last start's) and a bad
    block, each of them a block the gate drops (rx_before_sync); then an ONLINE, a packet of the
    node's own direction, which is bad (link_bad) whether the gate is open or not."""
    return b"".join([*(canmirror.encode_frame_in(frame) for frame in _frames(STALE_FRAMES)),
                     canmirror.encode_sync(0x5A5A5A5A), _bad_blocks()[0],
                     canmirror.encode_online(0x5A5A5A5A)])


def _sync(board: qemu.Board, link: socket.socket, image: elf.ElfFile, work: Path,
          uart1: Uart1Reader) -> tuple[int, dict[str, int]]:
    """The epoch, from the host's end: wait for two ONLINEs (the start's and a repeat: the node
    repeats until it is answered), write the stale packets and the SYNC with the node's nonce,
    and wait until the node is synced and has counted them all. The nonce, and the counts of the
    stopped guest then."""
    onlines = uart1.wait_onlines(2, WAIT_S)
    if len(onlines) < 2:
        pytest.fail(f"node A sent {len(onlines)} ONLINEs, not two, in {WAIT_S} s; see "
                    f"{work}/uart1.bin", pytrace=False)
    link.sendall(_stale() + canmirror.encode_sync(onlines[0]))

    def counts() -> dict[str, int]:
        return cm3node.read_can_stats(board, image, work / "stats.bin")

    deadline = time.monotonic() + WAIT_S
    while True:
        now = counts()
        if now["link_synced"] >= 1 and now["rx_before_sync"] >= STALE_FRAMES + 2:
            break
        if time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    board.stop()
    try:
        at_sync = counts()
    finally:
        board.cont()
    return onlines[0], at_sync


@pytest.fixture(scope="module")
def node(target_build, artifacts_root):
    """Node A with UART1 connected to the test (see the module's text), started and synced;
    killed after the module's tests."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    work = artifacts_root / "test_link_cm3"
    work.mkdir(parents=True, exist_ok=True)
    flash = work / "flash.bin"
    packed = image_format.pack(target_build["node_a"].read_bytes(),
                               image_format.parse_version("1.0.0"),
                               image_format.TARGETS["mps2-an385"])
    flash.write_bytes(flash_format.factory_state({0: packed}))
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(WAIT_S)
    board = qemu.Board(target_build["boot"], flash, work,
                       uart1=qemu.uart1_socket(listener.getsockname()[1]))
    image = elf.read(target_build["node_a.elf"])
    with listener, board:
        link, _ = listener.accept()
        uart1 = Uart1Reader(link, work / "uart1.bin")
        try:
            started = board.wait_for(STARTED, WAIT_S)
            if started.ended != "matched":
                pytest.fail(f"node A did not start ({started.ended}); see {work}/uart0.log\n"
                            f"{_tail(started.uart0)}", pytrace=False)
            nonce, at_sync = _sync(board, link, image, work, uart1)
            yield Node(board, link, image, work, uart1, nonce, at_sync)
        finally:
            board.kill()
            link.close()
            uart1.join()
    flash.unlink(missing_ok=True)


def _frames(count: int) -> list[can.Message]:
    """`count` frames of every kind: base and extended identifiers, remote frames, every length,
    data with zero bytes in it (COBS's work)."""
    frames = []
    for i in range(count):
        extended = i % 7 == 0
        remote = i % 11 == 0
        length = i % 9
        frames.append(can.Message(
            arbitration_id=(0x1234567 + i) & 0x1FFFFFFF if extended else (i * 37) & 0x7FF,
            is_extended_id=extended, is_remote_frame=remote, dlc=length,
            data=b"" if remote else bytes((i + k) & 0xFF for k in range(length))))
    return frames


def _block(packet: bytes) -> bytes:
    """`packet` (type, payload, CRC) on the wire as it is, right or not: COBS and the delimiter."""
    return canmirror.cobs_encode(packet) + bytes([canmirror.DELIMITER])


def _with_crc(body: bytes) -> bytes:
    return body + bytes([canmirror.crc8(body)])


def _bad_blocks() -> list[bytes]:
    """One block of each kind cm3_link.h's decoder calls bad."""
    good = _with_crc(bytes([canmirror.FRAME_IN]) + bytes(canmirror.FRAME_LEN))
    return [
        _block(good[:-1] + bytes([good[-1] ^ 0x01])),                       # BAD_CRC
        canmirror.encode_frame_in(can.Message(arbitration_id=0x123, data=b"\x11" * 8,
                                              is_extended_id=False))[:9] + b"\0",  # cut short
        _block(_with_crc(bytes([0x7F]) + bytes(canmirror.FRAME_LEN))),     # BAD_TYPE
        _block(_with_crc(bytes([canmirror.FRAME_IN]) + bytes(canmirror.FRAME_LEN - 1))),  # length
        b"\x55" * 100 + b"\0",                                               # BAD_OVERLONG
    ]


def _frames_no_bus_carries() -> list[bytes]:
    """Whole FRAME_IN packets, right CRC and length, whose 16-byte layout holds no frame of the
    bus (cm3_link_layout_to_frame(), can_udp_decode()'s checks): the error flag (bit 29), a
    length of 9, a base identifier above 0x7FF, a non-zero byte the layout keeps zero."""
    def layout(can_id: int, length: int, pad: bytes = bytes(3), data: bytes = bytes(8)) -> bytes:
        return _block(_with_crc(bytes([canmirror.FRAME_IN])
                                + struct.pack("<IB", can_id, length) + pad + data))

    return [layout(0x123 | 1 << 29, 2), layout(0x123, 9), layout(0x800, 2),
            layout(0x123, 2, pad=b"\0\x01\0")]


def _counts_once(node: Node, before: dict[str, int],
                 done: Callable[[dict[str, int]], bool]) -> dict[str, int]:
    """Wait until `done` holds for the counts' change since `before` (or WAIT_S passes), stop
    the CPU, and return the change in the stopped guest. The CPU runs again afterwards."""
    deadline = time.monotonic() + WAIT_S
    while True:
        now = node.counts()
        if done({key: now[key] - before[key] for key in now}) or time.monotonic() >= deadline:
            break
        time.sleep(0.05)
    node.board.stop()
    try:
        now = node.counts()
    finally:
        node.board.cont()
    return {key: now[key] - before[key] for key in now}


def _check_starts_once(console: str, work: Path) -> None:
    """One power-on, one start of the node, no fatal error: the console of the run in `work`."""
    path = work / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"a reset; see {path}\n{_tail(console)}"
    assert len(_NODE_START.findall(console)) == 1, f"see {path}"
    assert "FATAL" not in console, f"see {path}\n{_tail(console)}"


def _check_ran_without_a_reset(node: Node) -> None:
    _check_starts_once(node.board.uart0(), node.work)


def _wait_until(read: Callable[[], dict[str, int]],
                done: Callable[[dict[str, int]], bool]) -> dict[str, int]:
    """read() until `done` holds for it or WAIT_S passes; its last value."""
    deadline = time.monotonic() + WAIT_S
    while True:
        now = read()
        if done(now) or time.monotonic() >= deadline:
            return now
        time.sleep(0.05)


def test_through_the_bridge_node_a_sends_online_and_is_synced(board, ports):
    image = elf.read(board.build["node_a.elf"])

    def attempt():
        board.factory(board.image("node", "a"))
        with board.bridged(ports) as run:
            started = run.board.wait_for(STARTED, WAIT_S)
            assert started.ended == "matched", f"node A did not start; see {run.path}"
            _wait_until(lambda: cm3node.read_can_stats(run.board, image, run.path / "stats.bin"),
                        lambda counts: counts["link_synced"] >= 1)
            run.board.stop()
            stats = cm3node.read_can_stats(run.board, image, run.path / "stats.bin")
        return run, stats

    run, stats = board.repeat_on_watchdog(attempt)
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    data = (run.path / canbridge.UART1_FILE).read_bytes()
    mirror = canmirror.read(data)
    print(f"bridge {counters}; node {stats}")

    # The node's stream starts with a lone delimiter, then this start's ONLINE; its control
    # packets are that ONLINE, repeated until the SYNC came (one at least).
    assert mirror.control, f"no ONLINE in {run.path}/{canbridge.UART1_FILE}"
    nonce = mirror.control[0].value.nonce
    assert data.startswith(b"\0" + canmirror.encode_online(nonce)), data[:16].hex()
    assert {packet.value for packet in mirror.control} == {canmirror.Online(nonce)}
    assert not mirror.bad, mirror.bad[:3]
    # The bridge saw every one, as one start, and answered with SYNC.
    assert counters["onlines"] == len(mirror.control) and counters["starts"] == 1, counters
    assert counters["syncs"] >= 1 and counters["link_bad"] == 0, counters
    # The node: synced, its ONLINEs stopped there (all of them on the wire), nothing received
    # before the SYNC (the bridge writes nothing before it) and nothing bad.
    assert stats["link_synced"] == 1, stats
    assert stats["link_onlines"] == len(mirror.control), (stats, len(mirror.control))
    assert (stats["rx_before_sync"], stats["link_bad"]) == (0, 0), stats


@dataclass
class OverTheBus:
    """What the tester got from node A over the bus (every ping answered), and the node's counts
    at the end."""
    run: object
    version: str
    boot: diag.BootInfo
    session: bytes
    polls: list[diag.BootInfo]
    round_trips_s: list[float]
    stats: dict[str, int]


def _over_the_bus(board, ports, image: elf.ElfFile) -> OverTheBus:
    """One bridged run of node A, adopted from factory state: once it is synced, the pings and
    the UDS requests of the test below, then the CPU stopped and the counts copied out."""
    board.factory(board.image("node", "a"))
    with board.bridged(ports) as run:
        started = run.board.wait_for(STARTED, WAIT_S)
        assert started.ended == "matched", f"node A did not start; see {run.path}"
        synced = _wait_until(
            lambda: cm3node.read_can_stats(run.board, image, run.path / "stats.bin"),
            lambda counts: counts["link_synced"] >= 1)
        assert synced["link_synced"] == 1, synced
        tester = bus_module.open_bus(run.can)
        try:
            for length in range(9):
                payload = bytes((0xA0 + length + i) & 0xFF for i in range(length))
                tester.send(can.Message(arbitration_id=bus_module.ID_PING, data=payload,
                                        is_extended_id=False))
                pong = bus_module.wait_for(
                    tester, lambda m, p=payload: bus_module.is_pong(m) and bytes(m.data) == p,
                    timeout=ANSWER_S)
                assert pong is not None, (f"ping {payload.hex() or '(empty)'} not answered in "
                                          f"{ANSWER_S} s; see {run.path}")
        finally:
            tester.shutdown()
        with diag.connect(run.can) as client:
            version = diag.read_version(client)
            boot = diag.read_boot_info(client)
            client.change_session(3)
            client.tester_present()
            session = client.read_data_by_identifier(
                diag.DID_ACTIVE_SESSION).service_data.values[diag.DID_ACTIVE_SESSION]
            client.change_session(1)
            polls, round_trips = [], []
            for _ in range(POLLS):
                sent = time.perf_counter()
                polls.append(diag.read_boot_info(client))
                round_trips.append(time.perf_counter() - sent)
        run.board.stop()
        stats = cm3node.read_can_stats(run.board, image, run.path / "stats.bin")
    return OverTheBus(run, version, boot, session, polls, round_trips, stats)


def test_through_the_bridge_node_a_answers_pings_and_uds_requests(board, ports, capsys):
    image = elf.read(board.build["node_a.elf"])
    got = board.repeat_on_watchdog(lambda: _over_the_bus(board, ports, image))
    run, stats = got.run, got.stats
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    console = run.board.uart0()
    trips_ms = sorted(1000.0 * seconds for seconds in got.round_trips_s)
    figure = (f"22 FD 00 round trip over the bridge, {len(trips_ms)} polls: min "
              f"{trips_ms[0]:.1f} ms, median {statistics.median(trips_ms):.1f} ms, max "
              f"{trips_ms[-1]:.1f} ms (host time with QEMU un-icounted: a harness figure of this "
              f"host, not of the node)")
    (run.path / "round_trips.json").write_text(json.dumps(
        {"what": figure, "round_trips_ms": [round(1000.0 * s, 3) for s in got.round_trips_s]},
        indent=1))
    with capsys.disabled():   # into the job's log, passed or not
        print(f"\n{figure}")
    print(f"bridge {counters}; node {stats}")

    _check_starts_once(console, run.path)
    # Reception: every ping, of every length, was answered by a pong with its payload (asserted
    # as it came, in _over_the_bus()). ISO-TP and UDS: answers of several frames (22 F1 89, and
    # 22 FD 00: a first frame and consecutive frames, which only the tester's flow control,
    # received by the node, releases), a session change that took (10 03, then 22 F1 86 reads
    # it) and TesterPresent.
    assert got.version == "1.0.0", got.version
    assert (got.boot.handoff, got.boot.slot, got.boot.mode, got.boot.image_version) == \
        (True, "A", "confirmed", "1.0.0"), got.boot
    assert got.session == b"\x03", got.session
    assert got.polls == [got.boot] * POLLS, got.polls
    # The node: frames delivered into its receive FIFO, none lost, nothing bad, nothing before
    # its SYNC; its own frames all went out.
    assert stats["rx_delivered"] > 0 and stats["rx_delivered"] == stats["link_rx_packets"], stats
    # The receive cause raised for them, once per entry of UART1's interrupt that delivered any:
    # without it the receive task still finds the frames on its own timeout, later, so only the
    # count shows it.
    assert 0 < stats["rx_irqs"] <= stats["rx_delivered"], stats
    assert (stats["rx_fifo_overruns"], stats["link_bad"], stats["rx_before_sync"]) == (0, 0, 0), \
        stats
    assert stats["mirror_dropped"] == 0, stats
    # Every frame the bridge wrote to the guest is one the node delivered: each request was
    # answered, so its frames had all been read before the test sent the next.
    assert stats["rx_delivered"] == counters["frames_to_guest"], (stats, counters)
    assert (counters["link_bad"], counters["transport_overflow"],
            counters["bus_rx_overflow"]) == (0, 0, 0), counters


def test_before_its_sync_the_node_drops_everything_and_the_sync_opens_the_gate(node):
    at_sync = node.at_sync
    print(f"node at the SYNC {at_sync}; ONLINEs read before it {len(node.uart1.onlines)}")
    _check_ran_without_a_reset(node)
    # The test answered only after two ONLINEs: the node repeats until it is answered.
    assert at_sync["link_synced"] == 1, at_sync
    assert at_sync["link_onlines"] >= 2, at_sync
    # Every stale block dropped (the FRAME_INs, the other start's SYNC, the bad block), the
    # echoed ONLINE bad, nothing delivered.
    assert at_sync["rx_before_sync"] == STALE_FRAMES + 2, at_sync
    assert (at_sync["link_bad"], at_sync["link_rx_packets"]) == (1, 0), at_sync
    # The stream: a lone delimiter, then the start's ONLINE; each ONLINE with the same nonce.
    assert bytes(node.uart1.data).startswith(b"\0" + canmirror.encode_online(node.nonce))
    assert set(node.uart1.onlines) == {node.nonce}, node.uart1.onlines


def test_once_synced_the_node_sends_no_more_online(node):
    # At least a second of guest time after the SYNC (two more lines of the once-a-second
    # ALIVE): five repeat periods, had the repeats not stopped.
    alive = len(re.findall(ALIVE, node.board.uart0()))
    later = node.board.wait_for(ALIVE, WAIT_S, count=alive + 2)
    assert later.ended == "matched", f"node A stopped running; see {node.work}/uart0.log"
    node.board.stop()
    try:
        counts = node.counts()
    finally:
        node.board.cont()
    assert counts["link_onlines"] == node.at_sync["link_onlines"], (counts, node.at_sync)
    assert len(node.uart1.wait_onlines(0, 0)) == counts["link_onlines"], counts


def test_frame_in_packets_written_to_uart1_are_each_counted_once(node):
    before = node.counts()
    frames = _frames(FRAMES)
    node.link.sendall(b"".join(canmirror.encode_frame_in(frame) for frame in frames))

    change = _counts_once(node, before, lambda c: c["link_rx_packets"] + c["link_bad"] >= FRAMES)

    # A reset first: it would make the counts' change meaningless.
    _check_ran_without_a_reset(node)
    assert (change["link_rx_packets"], change["link_bad"]) == (FRAMES, 0), change
    assert (change["rx_before_sync"], change["link_synced"]) == (0, 0), change
    # Each one's frame into the receive FIFO, which holds more than FRAMES: none lost, whatever
    # the receive task took meanwhile.
    assert (change["rx_delivered"], change["rx_fifo_overruns"]) == (FRAMES, 0), change
    assert 0 < change["rx_irqs"] <= FRAMES, change


def test_bad_blocks_are_counted_as_bad_and_the_packets_after_them_still_decode(node):
    before = node.counts()
    # The decoder's bad blocks, and whole packets of the node's own direction (an echo), which
    # the gate calls bad.
    message = can.Message(arbitration_id=0x123, data=b"\x01\x02", is_extended_id=False)
    bad = [*_bad_blocks(), canmirror.encode_frame(message), canmirror.encode_online(node.nonce),
           *_frames_no_bus_carries()]
    good = [canmirror.encode_frame_in(frame) for frame in _frames(len(bad))]
    # Each bad block followed by a good packet: a bad block must not take the next one with it.
    # Two empty blocks (lone delimiters) at the start: neither a packet nor bad. A SYNC once the
    # gate is open, the node's own one again (the bridge answers a repeated ONLINE so), is
    # neither delivered nor bad.
    data = (b"\0\0" + canmirror.encode_sync(node.nonce)
            + b"".join(block + packet for block, packet in zip(bad, good)))
    node.link.sendall(data)

    change = _counts_once(node, before,
                          lambda c: c["link_rx_packets"] + c["link_bad"] >= len(bad) + len(good))

    _check_ran_without_a_reset(node)
    assert (change["link_rx_packets"], change["link_bad"]) == (len(good), len(bad)), change
    assert (change["rx_before_sync"], change["link_synced"]) == (0, 0), change
    # Only the good packets' frames reach the receive FIFO: not those no bus carries.
    assert (change["rx_delivered"], change["rx_fifo_overruns"]) == (len(good), 0), change
    assert 0 < change["rx_irqs"] <= len(good), change
