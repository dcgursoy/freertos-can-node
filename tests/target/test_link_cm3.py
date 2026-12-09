# SPDX-License-Identifier: MIT
"""UART1's link on the Cortex-M3 node (platform/cm3/cm3_can.c): the epoch that opens it
(cm3_can.h, THE EPOCH) and its receive side (UART1_RX_Handler), which cuts the bytes the host
writes into cm3_link.h's packets, puts them through the epoch gate, counts them and hands the
frame of each FRAME_IN to the wire of the CAN controller model, which delivers it into the node's
receive FIFO, where the CAN driver takes it.

The first three tests run node A on a bus through the bridge (TargetBoard.bridged(),
conftest.py; fcn_tools.canbridge). In the first the node's stream starts with a lone delimiter and
ONLINE, the bridge answers each ONLINE with SYNC, and the node is synced, having received nothing
before it. In the second the test is a tester on that bus: the node answers pings with pongs and
UDS requests over ISO-TP (fcn_tools.diag: udsoncan and can-isotp, the host's oracle), so
reception, ISO-TP and UDS run on the target. The test times 50 requests of 22 FD 00 one after
another and prints the round trips' minimum, median and maximum (also in round_trips.json of the
run): a figure of the harness on the host that runs it (QEMU without -icount, the link's bytes
paced by the host), never asserted, from which the flasher's --slow-link wait for a late answer
is sized. In the third the tester asks for an ECUReset and gets its 51 01, which the node's reset
report sends if UART1's transmit interrupt has not (cm3_can.h, AT A RESET); it sends pings from
the request until the bridge has the new start's ONLINE, and the new start answers none of those
the bridge had read before that ONLINE (what the bridge wrote for the old start is dropped, by
the bridge or by the new start's gate), and answers a ping sent after its SYNC.

The fourth runs node A with UART1 on a Unix socket of its own that it stops reading after the
SYNC, so that the node's ring fills, and asks for an ECUReset then: the reset report's flush
gives up at its bound and counts what it left, and the reset's cause stays REQUESTED.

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
frame of the bus in link_bad, nothing twice and nothing more; the frames delivered by the model
(model_rx_frames, the model's own count), none lost on its wire (wire_overruns, rx_lost_fault);
some of them delivered by the receive interrupt's own pass (link_rx_delivered, which only that
pass counts: without it the other entry points' passes would deliver every frame, later); the
driver's ISR called for the frames (rx_irqs) at least once and at most once per frame. The
frames delivered go to the application as from a bus; one of them is a ping, answered with a
pong that the reader takes. The last test writes SIMs, the simulation's commands, among frames:
each is carried out or refused, packet by packet as QEMU delivers them, and answered with a
SIM_DONE, which the reader takes too.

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
import tempfile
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
#: The first id of the statuses the SIM test polls with, and the most it sends.
SIM_POLL_ID = 0x50
SIM_POLLS = 100
#: How long the tester waits for a pong: far above what it needs (milliseconds); never a figure.
#: Shorter than WAIT_S, so that a node that receives nothing fails the test well within its
#: timeout. A UDS request waits for udsoncan's P2client, fcn_tools.diag's 1 s.
ANSWER_S = 10.0

#: The ECUReset case pings while the node restarts, one ping each PING_GAP_S (host time), until
#: the bridge has the new start's ONLINE: about 20 pings in a restart on the development laptop,
#: a count of the host, never asserted beyond one.
PING_GAP_S = 0.002
#: The second and third lines of counts in the node's reset report (node_main_cm3.c,
#: reset_report()), one after the other.
_CAN_COUNTS = re.compile(r"^counts: can (\d+) done, (\d+) aborted, (\d+) refused, mirror (\d+) "
                         r"dropped\r?\ncounts: link (\d+) received, (\d+) bad; wire at reset "
                         r"(\d+) drained, (\d+) cut\r?$", re.MULTILINE)
#: The fourth line, the controller model's counts (cm3_can.h, cm3_can_stats_t).
_MODEL_COUNTS = re.compile(r"^can model: tx (\d+), tx_failed (\d+), late_resyncs \d+, state "
                           r"changes (\d+), passes \d+, timer (\d+)\r?$", re.MULTILINE)
#: The bytes cm3_can.c's transmit ring holds (CM3_CAN_MIRROR_RING_BYTES); the stalled case reads
#: its size from the ELF and checks it against this.
RING_BYTES = 8192

_BOOT_START = re.compile(r"I boot: fcn_boot \S+ starting: reset cause (\w+)")
_NODE_START = re.compile(r"I main: fcn_node \S+ starting")


class Uart1Reader:
    """What the node transmits, read off the host's end of UART1 in a thread of its own until
    the connection ends: every byte into `path` and `data`, and the nonces of its ONLINEs and
    its SIM_DONEs as they come (canmirror.StreamDecoder, the node's direction)."""

    def __init__(self, link: socket.socket, path: Path) -> None:
        self.data = bytearray()
        self.onlines: list[int] = []
        self.sim_dones: list[canmirror.SimDone] = []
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
                    for item in self._decoder.feed(data):
                        if not isinstance(item, canmirror.Packet):
                            continue
                        if item.type == canmirror.ONLINE:
                            self.onlines.append(item.value.nonce)
                        elif item.type == canmirror.SIM_DONE:
                            self.sim_dones.append(item.value)
                    self._changed.notify_all()

    def wait_onlines(self, count: int, timeout: float) -> list[int]:
        """The nonces of the ONLINEs read so far, once there are `count` (or `timeout` ran
        out)."""
        with self._changed:
            self._changed.wait_for(lambda: len(self.onlines) >= count, timeout)
            return list(self.onlines)

    def wait_sim_done(self, sim_id: int, timeout: float) -> canmirror.SimDone | None:
        """The SIM_DONE with `sim_id` read last, once there is one (None if `timeout` ran
        out)."""
        def last() -> canmirror.SimDone | None:
            return next((done for done in reversed(self.sim_dones) if done.id == sim_id), None)

        with self._changed:
            self._changed.wait_for(lambda: last() is not None, timeout)
            return last()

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


def _factory_flash(target_build, work: Path) -> Path:
    """The flash file of a run of node A in `work`, adopted from lib/boot's factory state; the
    test skipped, or failed with FCN_REQUIRE_TARGET=1, if there is no QEMU to run it."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    work.mkdir(parents=True, exist_ok=True)
    flash = work / "flash.bin"
    packed = image_format.pack(target_build["node_a"].read_bytes(),
                               image_format.parse_version("1.0.0"),
                               image_format.TARGETS["mps2-an385"])
    flash.write_bytes(flash_format.factory_state({0: packed}))
    return flash


@pytest.fixture(scope="module")
def node(target_build, artifacts_root):
    """Node A with UART1 connected to the test (see the module's text), started and synced;
    killed after the module's tests."""
    work = artifacts_root / "test_link_cm3"
    flash = _factory_flash(target_build, work)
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


def _all_received(counts: dict[str, int]) -> bool:
    """Every frame handed to the model (a FRAME_IN that holds one: link_rx_packets, no SIM being
    sent here) has an outcome: delivered at its end of frame on the modelled bus, which can come
    after its packet was counted, or counted lost."""
    return (counts["rx_delivered"] + counts["rx_fifo_overruns"] + counts["wire_overruns"]
            + counts["rx_lost_fault"]) >= counts["link_rx_packets"]


def _check_through_the_model(counts: dict[str, int]) -> None:
    """The frames received went through the controller model, which delivered each of them and
    lost none (counts, or their change, of the stopped guest). The stop can fall inside a pass,
    after it counted a delivery and before it copied the model's count, so model_rx_frames may
    trail by up to a pass's deliveries (cm3node.read_can_stats). UART1's receive interrupt ran
    its own pass after handing frames in, and that pass delivered some of them: a frame that
    reaches a free bus ends at its arrival (can_ctrl.h, Receive), and only one that arrives while
    a frame of the node's is on the bus waits for a later pass. The passes of the other entry
    points (a transmission, TIMER1) would deliver every frame as well, only later, so
    link_rx_delivered, which only the receive interrupt's pass counts, is what shows that pass.
    It needs no more than a few frames: each case here sends at least 11, at the link's rate."""
    delivered = counts["rx_delivered"] + counts["rx_fifo_overruns"]
    lead = cm3node.CAN_WIRE_QUEUE + cm3node.CAN_ACTION_QUEUE
    assert counts["model_rx_frames"] > 0, counts
    assert 0 <= delivered - counts["model_rx_frames"] <= lead, counts
    assert (counts["wire_overruns"], counts["rx_lost_fault"]) == (0, 0), counts
    assert 0 < counts["link_rx_delivered"] <= counts["rx_delivered"], counts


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
    # The node: frames delivered into its receive FIFO by the model, none lost, nothing bad,
    # nothing before its SYNC; its own frames all went out.
    assert stats["rx_delivered"] > 0 and stats["rx_delivered"] == stats["link_rx_packets"], stats
    _check_through_the_model(stats)
    # The receive cause raised for them, once per pass of the model that delivered any (from any
    # of its entry points: UART1's receive interrupt, TIMER1 or IRQ 31): without it the receive
    # task still finds the frames on its own timeout, later, so only the count shows it.
    assert 0 < stats["rx_irqs"] <= stats["rx_delivered"], stats
    assert (stats["rx_fifo_overruns"], stats["link_bad"], stats["rx_before_sync"]) == (0, 0, 0), \
        stats
    assert stats["mirror_dropped"] == 0, stats
    # Every frame the bridge wrote to the guest is one the node delivered: each request was
    # answered, so its frames had all been read before the test sent the next.
    assert stats["rx_delivered"] == counters["frames_to_guest"], (stats, counters)
    assert (counters["link_bad"], counters["transport_overflow"],
            counters["bus_rx_overflow"]) == (0, 0, 0), counters


@dataclass
class AcrossAReset:
    """What the tester got across node A's ECUReset (the case below): the response, the payloads
    of the pings it sent during the restart and how many of them, at least, the bridge had read
    before the new start's ONLINE (the stale ones, the first `stale` payloads), the bridge's
    counters just before the request, the fresh ping, the host's seconds from the start of the
    ECUReset's thread (its connection, then the request) to the first snapshot of the bridge's
    counters with the new start's ONLINE (a harness figure, at the ping loop's granularity), and
    the new start's counts at the end."""
    run: object
    response: bytes
    payloads: list[bytes]
    stale: int
    before_reset: dict
    fresh: bytes
    restart_s: float
    stats: dict[str, int]


def _across_a_reset(board, ports, image: elf.ElfFile) -> AcrossAReset:
    """One bridged run of node A, adopted from factory state: once it is synced, an ECUReset,
    asked in a thread of its own, and meanwhile pings until the bridge has the new start's
    ONLINE; the wait for the new start's SYNC, a fresh ping, and the CPU stopped and the new
    start's counts copied out. The pings start with the request, not after its answer: the
    restart is over within tens of milliseconds, before udsoncan hands the answer back. A ping
    the old start takes before its reset is answered then, before the new start's ONLINE in the
    stream.

    Which pings are stale: the bridge's counters() is one snapshot, under the lock that its bus
    reader takes to count a frame (frames_in) and its guest reader to answer an ONLINE (starts).
    So in a snapshot with starts 1, every frame frames_in counts was read before the new start's
    ONLINE, and the bridge reads the tester's frames in their order: the first frames_in - base
    pings are stale, whatever the timing. A ping read later is not counted as stale, even if it
    was sent before the restart ended."""
    def counts() -> dict[str, int]:
        return cm3node.read_can_stats(run.board, image, run.path / "stats.bin")

    board.factory(board.image("node", "a"))
    with board.bridged(ports) as run:
        started = run.board.wait_for(STARTED, WAIT_S)
        assert started.ended == "matched", f"node A did not start; see {run.path}"
        assert _wait_until(counts, lambda c: c["link_synced"] >= 1)["link_synced"] == 1
        tester = bus_module.open_bus(run.can)
        answer: dict[str, object] = {}

        def ecu_reset() -> None:
            try:
                with diag.connect(run.can) as client:
                    answer["response"] = bytes(client.ecu_reset(1).original_payload)
            except Exception as error:  # reported by the test, with the run's directory
                answer["error"] = error

        asking = threading.Thread(target=ecu_reset, daemon=True)
        try:
            before_reset = run.bridge.counters()
            asking.start()
            asked = time.monotonic()
            payloads: list[bytes] = []
            stale = 0
            while True:
                snapshot = run.bridge.counters()
                if snapshot["starts"] >= 2 or time.monotonic() >= asked + WAIT_S:
                    break
                # The frames read since the request was asked, but for the request itself (a
                # single frame): if the bridge has not read it yet, one ping fewer than it read,
                # never more.
                stale = max(0, snapshot["frames_in"] - before_reset["frames_in"] - 1)
                payloads.append(b"RST" + struct.pack("<I", len(payloads)))
                tester.send(can.Message(arbitration_id=bus_module.ID_PING, data=payloads[-1],
                                        is_extended_id=False))
                time.sleep(PING_GAP_S)
            restart_s = time.monotonic() - asked
            assert snapshot["starts"] == 2, f"no new start's ONLINE; see {run.path}"
            asking.join(WAIT_S)
            assert "error" not in answer and not asking.is_alive(), \
                f"ECUReset: {answer.get('error', 'no answer')}; see {run.path}"
            response = answer["response"]
            assert _wait_until(counts, lambda c: c["link_synced"] >= 1)["link_synced"] == 1, \
                f"the new start is not synced; see {run.path}"
            fresh = b"FRESH"
            tester.send(can.Message(arbitration_id=bus_module.ID_PING, data=fresh,
                                    is_extended_id=False))
            pong = bus_module.wait_for(tester, lambda m: bus_module.is_pong(m)
                                       and bytes(m.data) == fresh, timeout=ANSWER_S)
            assert pong is not None, f"the fresh ping not answered in {ANSWER_S} s; see {run.path}"
        finally:
            tester.shutdown()
        run.board.stop()
        stats = counts()
    return AcrossAReset(run, response, payloads, stale, before_reset, fresh, restart_s, stats)


def test_through_the_bridge_an_ecu_reset_is_answered_and_the_new_start_takes_no_stale_frame(
        board, ports, capsys):
    image = elf.read(board.build["node_a.elf"])
    # The ECUReset's own start (REQUESTED) does not rule out the repetition for a watchdog's.
    got = board.repeat_on_watchdog(lambda: _across_a_reset(board, ports, image),
                                   expected_starts=("REQUESTED",))
    run, stats = got.run, got.stats
    counters = json.loads((run.path / canbridge.COUNTERS_FILE).read_text())
    console = run.board.uart0()
    with capsys.disabled():   # into the job's log, passed or not
        print(f"\nECUReset over the bridge: {got.restart_s:.3f} s from the start of the request's "
              f"thread (connection and request) to the bridge's counters showing the new start "
              f"(host time with QEMU un-icounted, at the ping loop's granularity: a harness "
              f"figure)")
    print(f"bridge {counters}; new start {stats}")

    # The positive response came, and the node reset at the request (not by its watchdog,
    # which bridged() would have reported), once.
    assert got.response == b"\x51\x01", got.response.hex()
    assert _BOOT_START.findall(console) == ["POWER_ON", "REQUESTED"], \
        f"see {run.path}/uart0.log\n{_tail(console)}"
    assert len(_NODE_START.findall(console)) == 2 and "FATAL" not in console, \
        f"see {run.path}/uart0.log\n{_tail(console)}"
    # The reset report's counts of the old start: the request received, nothing bad, and
    # nothing left in UART1's ring that the flush could not send.
    reports = _CAN_COUNTS.findall(console)
    assert len(reports) == 1, f"{len(reports)} reset reports; see {run.path}/uart0.log"
    _, _, _, dropped, received, bad, drained, cut = (int(word) for word in reports[0])
    print(f"the old start's reset report: {reports[0]}")
    assert (dropped, bad, cut) == (0, 0, 0) and received >= 1, reports[0]
    # Every frame done went through the model, each sent at its first attempt (the model
    # acknowledges them, and the tester's frames it receives only win or lose arbitration against
    # them, which is no failed attempt), with no change of state, and TIMER1's one-shots woke it.
    # The report reads the counts with every interrupt masked, after the last pass ended, so the
    # model's count is the done count.
    done = int(reports[0][0])
    models = _MODEL_COUNTS.findall(console)
    assert len(models) == 1, f"{len(models)} model counts; see {run.path}/uart0.log"
    model_tx, failed, state_changes, timer = (int(word) for word in models[0])
    assert (model_tx, failed, state_changes) == (done, 0, 0) and timer > 0, \
        (reports[0], models[0])

    # Pings fell into the restart: the bridge had read some before the new start's ONLINE, so
    # each of those was either written for the old start (before the new SYNC) or emptied out
    # of the queue by that ONLINE.
    print(f"pings during the restart: {len(got.payloads)} sent, {got.stale} read by the bridge "
          f"before the new start's ONLINE (stale)")
    assert got.stale >= 1, (f"no ping was read before the new start's ONLINE ({len(got.payloads)} "
                            f"sent): nothing stale to show")
    assert counters["starts"] == 2 and counters["link_bad"] == 0, counters
    # Something of them reached the new start before its SYNC, or was emptied out of the queue.
    dropped_offline = counters["dropped_offline"] - got.before_reset["dropped_offline"]
    assert stats["rx_before_sync"] >= 1 or dropped_offline >= 1, (stats, counters)

    # The node's stream: the new start answered none of the restart pings, and the fresh ping.
    packets = [item for item in canmirror.StreamDecoder(canmirror.NODE_TO_HOST).feed(
        (run.path / canbridge.UART1_FILE).read_bytes()) if isinstance(item, canmirror.Packet)]
    nonces = [packet.value.nonce for packet in packets if packet.type == canmirror.ONLINE]
    new_start = next(i for i, packet in enumerate(packets)
                     if packet.type == canmirror.ONLINE and packet.value.nonce != nonces[0])
    pongs = [bytes(packet.value.data) for packet in packets[new_start:]
             if packet.type == canmirror.FRAME_OUT and bus_module.is_pong(packet.value)]
    old_pongs = [bytes(packet.value.data) for packet in packets[:new_start]
                 if packet.type == canmirror.FRAME_OUT and bus_module.is_pong(packet.value)]
    stale = set(got.payloads[:got.stale])
    print(f"restart pings the old start answered before its reset: {len(old_pongs)}")
    assert not stale & set(pongs), sorted(stale & set(pongs))
    assert got.fresh in pongs, pongs
    # The new start: synced, nothing bad, its frames all out.
    assert (stats["link_synced"], stats["link_bad"], stats["mirror_dropped"]) == (1, 0, 0), stats


def _ring_fill(board: qemu.Board, image: elf.ElfFile, scratch: Path) -> int:
    """The bytes cm3_can.c's transmit ring holds (head minus tail), CPU stopped by the caller."""
    def word(name: str) -> int:
        symbol = cm3node.local_symbol(image, "cm3_can.c", name)
        return struct.unpack("<I", board.memsave(symbol.value, 4, scratch))[0]

    return (word("s_mirror_head") - word("s_mirror_tail")) & 0xFFFFFFFF


def test_a_reset_report_cuts_what_a_host_that_stopped_reading_left_in_the_ring(
        target_build, artifacts_root):
    """cm3_can.h, AT A RESET: the reset report's flush waits for room on UART1 only so long.
    Node A runs with UART1 a client of the test's Unix socket (not TCP, whose buffers would take
    minutes of the node's bytes: a Unix socket takes about 280 of QEMU's one-byte writes, see
    docs/target.md). The test answers the node's ONLINE with SYNC and then reads nothing more, so
    that UART1 soon has no room: the node's ring fills and drops packets. Then the test writes
    an ECUReset request (02 11 01, a single frame to the diagnostic request ID) as a FRAME_IN.
    The node resets at the request, not by its watchdog (the cause the next start reads is
    REQUESTED): the flush gave up at its bound. Its report counts what it left (cut) and what it
    sent (drained), at least what the ring held when the request was written and at most the
    ring's size: nothing leaves the ring meanwhile, as nothing reads. That fails if the reset
    report does not call the flush (both 0), or if the flush waits without a bound (a WATCHDOG
    start, and no report)."""
    image = elf.read(target_build["node_a.elf"])
    assert cm3node.local_symbol(image, "cm3_can.c", "s_mirror").size == RING_BYTES
    work = artifacts_root / "test_link_cm3_stalled"
    flash = _factory_flash(target_build, work)
    # Short: a Unix socket's path has room for about 100 bytes, an artifacts path may not fit.
    socket_dir = tempfile.TemporaryDirectory(prefix="fcn-stall-")
    path = Path(socket_dir.name) / "uart1"
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    listener.bind(str(path))
    listener.listen(1)
    listener.settimeout(WAIT_S)
    board = qemu.Board(target_build["boot"], flash, work,
                       uart1=["-chardev", f"socket,id=u1,path={path},server=off",
                              "-serial", "chardev:u1"])

    def counts() -> dict[str, int]:
        return cm3node.read_can_stats(board, image, work / "stats.bin")

    with socket_dir, listener, board:
        link, _ = listener.accept()
        try:
            started = board.wait_for(STARTED, WAIT_S)
            assert started.ended == "matched", f"node A did not start; see {work}/uart0.log"
            # The start's ONLINE, answered; from here on the test reads nothing.
            decoder = canmirror.StreamDecoder(canmirror.NODE_TO_HOST)
            link.settimeout(WAIT_S)
            nonce = None
            while nonce is None:
                data = link.recv(4096)
                assert data, f"UART1's connection ended before an ONLINE; see {work}"
                nonce = next((item.value.nonce for item in decoder.feed(data)
                              if isinstance(item, canmirror.Packet)
                              and item.type == canmirror.ONLINE), None)
            link.sendall(canmirror.encode_sync(nonce))
            stalled = time.monotonic()
            assert _wait_until(counts, lambda c: c["link_synced"] >= 1)["link_synced"] == 1
            full = _wait_until(counts, lambda c: c["mirror_dropped"] >= 1)
            assert full["mirror_dropped"] >= 1, \
                f"the node's ring never filled in {WAIT_S} s with nothing read: {full}"
            filled_s = time.monotonic() - stalled
            board.stop()
            try:
                held = _ring_fill(board, image, work / "ring.bin")
            finally:
                board.cont()
            request = can.Message(arbitration_id=diag.REQUEST_ID, is_extended_id=False,
                                  data=b"\x02\x11\x01" + b"\xCC" * 5)
            link.sendall(canmirror.encode_frame_in(request))
            restarted = board.wait_for(STARTED, WAIT_S, count=2)
            console = board.uart0()
        finally:
            board.kill()
            link.close()
    print(f"ring full {filled_s:.1f} s after the SYNC with nothing read (host-dependent); "
          f"{held} B in the ring when the request was written")
    assert restarted.ended == "matched", f"no new start; see {work}/uart0.log\n{_tail(console)}"
    assert _BOOT_START.findall(console) == ["POWER_ON", "REQUESTED"], \
        f"see {work}/uart0.log\n{_tail(console)}"
    assert "FATAL" not in console, f"see {work}/uart0.log\n{_tail(console)}"
    reports = _CAN_COUNTS.findall(console)
    assert len(reports) == 1, f"{len(reports)} reset reports; see {work}/uart0.log"
    _, _, _, dropped, received, bad, drained, cut = (int(word) for word in reports[0])
    print(f"the reset report: {reports[0]}")
    assert dropped >= 1 and received >= 1 and bad == 0, reports[0]
    assert cut >= 1, f"the flush left nothing in the ring: {reports[0]}"
    assert RING_BYTES - canmirror.WIRE_LEN < held <= drained + cut <= RING_BYTES, \
        (held, reports[0])
    flash.unlink(missing_ok=True)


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
    received = (at_sync["model_rx_frames"], at_sync["rx_delivered"],
                at_sync["link_rx_delivered"])
    assert received == (0, 0, 0), at_sync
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

    change = _counts_once(node, before, lambda c: c["link_rx_packets"] + c["link_bad"] >= FRAMES
                          and _all_received(c))

    # A reset first: it would make the counts' change meaningless.
    _check_ran_without_a_reset(node)
    assert (change["link_rx_packets"], change["link_bad"]) == (FRAMES, 0), change
    assert (change["rx_before_sync"], change["link_synced"]) == (0, 0), change
    # Each one's frame through the model into the receive FIFO, which holds more than FRAMES:
    # none lost, whatever the receive task took meanwhile. None lost on the model's wire either,
    # which assumes the link is slower than the bus: the 64-frame wire queue would fill only if
    # these 500 frames (81 ms on the bus) came in under about 71 ms, about 140 kB/s on UART1.
    assert (change["rx_delivered"], change["rx_fifo_overruns"]) == (FRAMES, 0), change
    _check_through_the_model(change)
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
                          lambda c: c["link_rx_packets"] + c["link_bad"] >= len(bad) + len(good)
                          and _all_received(c))

    _check_ran_without_a_reset(node)
    assert (change["link_rx_packets"], change["link_bad"]) == (len(good), len(bad)), change
    assert (change["rx_before_sync"], change["link_synced"]) == (0, 0), change
    # Only the good packets' frames reach the receive FIFO: not those no bus carries.
    assert (change["rx_delivered"], change["rx_fifo_overruns"]) == (len(good), 0), change
    _check_through_the_model(change)
    assert 0 < change["rx_irqs"] <= len(good), change


def test_sim_packets_are_carried_out_in_order_with_the_frames_and_answered(node):
    """The simulation's commands over the link (cm3_can.h, THE SIMULATION), as the bridge's sim
    port sends them: each SIM the gate delivers is queued, carried out by the pass that ends the
    receive interrupt's entry, packet by packet as QEMU delivers them, and answered with a
    SIM_DONE carrying its id and the controller as that pass left it. Only commands that leave
    node A as it was: a status, an op the node does not know (refused), and one injected receive
    error, which destroys the next frame received and no other, and raises REC to 1 until the
    frame after it succeeds."""
    before = node.counts()
    first = node.uart1.wait_sim_done(0x40, 0)
    assert first is None, first                   # the ids are this test's alone
    frames = _frames(2)
    # The baseline is answered before the injection is sent. A pass answers its SIMs after it
    # has run the model, so a status sent with the injection and the first frame can already
    # count that frame destroyed, when one receive interrupt takes all of them late enough.
    node.link.sendall(canmirror.encode_sim(0x40, canmirror.SIM_STATUS))
    status = node.uart1.wait_sim_done(0x40, WAIT_S)
    assert status is not None, node.uart1.sim_dones
    node.link.sendall(canmirror.encode_sim(0x41, 9)
                      + canmirror.encode_sim(0x42, canmirror.SIM_INJECT_RX, 1)
                      + canmirror.encode_frame_in(frames[0]))
    refused = node.uart1.wait_sim_done(0x41, WAIT_S)
    injected = node.uart1.wait_sim_done(0x42, WAIT_S)
    answered = (status, refused, injected)
    assert None not in answered, node.uart1.sim_dones
    # Statuses until one shows the first frame destroyed, at its end of frame on the modelled
    # bus, which comes after its packet: as the bridge's can.status would poll. The injection's
    # own answer may show it already, for the same reason; then the first status does too.
    destroyed = None
    polls = 0
    deadline = time.monotonic() + WAIT_S
    while polls < SIM_POLLS and time.monotonic() < deadline:
        node.link.sendall(canmirror.encode_sim(SIM_POLL_ID + polls, canmirror.SIM_STATUS))
        answer = node.uart1.wait_sim_done(SIM_POLL_ID + polls, WAIT_S)
        polls += 1
        assert answer is not None, node.uart1.sim_dones
        if answer.counters["rx_errors"] != status.counters["rx_errors"]:
            destroyed = answer
            break
        time.sleep(0.1)
    assert destroyed is not None, (polls, node.uart1.sim_dones[-1])
    # The second frame, then a status once it was delivered.
    node.link.sendall(canmirror.encode_frame_in(frames[1]))
    change = _counts_once(node, before, lambda c: c["link_rx_packets"] >= 3 + polls + len(frames)
                          and c["rx_delivered"] >= 1)
    node.link.sendall(canmirror.encode_sim(0x43, canmirror.SIM_STATUS))
    after = node.uart1.wait_sim_done(0x43, WAIT_S)
    assert after is not None, node.uart1.sim_dones

    _check_ran_without_a_reset(node)
    assert [(done.id, done.op, done.ok) for done in (*answered, after)] == [
        (0x40, canmirror.SIM_STATUS, 1), (0x41, 9, 0), (0x42, canmirror.SIM_INJECT_RX, 1),
        (0x43, canmirror.SIM_STATUS, 1)]
    # Node A as it was: error active, no fault; the answers carry the driver's own counts too.
    assert (status.state, status.fault, status.tec, status.rec) == (0, 0, 0, 0), status
    assert status.counters["rx_before_sync"] == node.at_sync["rx_before_sync"], status
    # The injected error destroyed the first frame (the model's rx_errors, not delivered) and
    # raised REC by 1 (ISO 11898-1's rule 1): still error active, TEC untouched.
    assert destroyed.counters["rx_errors"] - status.counters["rx_errors"] == 1, destroyed
    assert destroyed.counters["rx_frames"] == status.counters["rx_frames"], destroyed
    assert (destroyed.state, destroyed.fault, destroyed.tec, destroyed.rec) == (0, 0, 0, 1), \
        destroyed
    # The second was delivered, and its success took REC back to 0.
    assert after.counters["rx_errors"] - status.counters["rx_errors"] == 1, (status, after)
    assert after.counters["rx_frames"] - status.counters["rx_frames"] == 1, (status, after)
    assert (after.state, after.tec, after.rec) == (0, 0, 0), after
    assert (change["link_rx_packets"], change["link_bad"]) == (3 + polls + len(frames), 0), \
        change
    assert (change["sim_applied"], change["sim_refused"]) == (2 + polls, 1), change
    assert (change["rx_delivered"], change["rx_fifo_overruns"]) == (1, 0), change
