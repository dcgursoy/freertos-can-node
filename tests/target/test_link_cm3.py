# SPDX-License-Identifier: MIT
"""UART1's receive side on the Cortex-M3 node (platform/cm3/cm3_can.c, UART1_RX_Handler): the
bytes the host writes reach the node, which cuts them into cm3_link.h's packets and counts them.

Node A, adopted from lib/boot's factory state, runs with UART1 a TCP client of the test's own
listener (fcn_tools.qemu.uart1_socket(); no bridge): the test is the host's end of the link. Once
the console says the scheduler starts, cm3_can_start() has turned the receiver on, and the test
writes packets to the socket. It waits until the node's counts (cm3_can.c's s_stats, read out of
the guest with QMP memsave, fcn_tools.cm3node.read_can_stats()) have taken them all in, stops
the CPU over QMP and asserts the counts of the stopped guest exactly: every whole packet in
link_rx_packets, every bad block in link_bad, nothing twice and nothing more. The node acts on no
packet yet, so it runs on as without a link; what it transmits (the mirror) is read off the
socket into uart1.bin, so that its sends never wait on the test.

The node's QEMU process is shared by the tests of this module; each asserts the change of the
counts across its own packets. QEMU runs without -icount: no time here is a figure, and a wait is
for an outcome, with a timeout far above what it needs. The console, uart1.bin and QEMU's log
are in the artifacts directory, test_link_cm3/.
"""
from __future__ import annotations

import os
import re
import socket
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import can
import pytest

from fcn_tools import canmirror, cm3node, elf, qemu
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format

pytestmark = [pytest.mark.target, pytest.mark.timeout(300)]

#: How long a wait for the node's start or for its counts may take: far above what it needs
#: (a few seconds for 500 packets on a laptop); never a figure.
WAIT_S = 90.0
#: The node's line after cm3_can_start(), whose receiver is on from then (node_main_cm3.c).
STARTED = r"I main: scheduler starting"
#: FRAME_IN packets the first case writes, in one go (10,000 B, which the socket holds whole):
#: QEMU hands the node one byte per DATA read, so the interrupt runs many times and the node's
#: reads pace the rest.
FRAMES = 500

_BOOT_START = re.compile(r"I boot: fcn_boot \S+ starting: reset cause (\w+)")
_NODE_START = re.compile(r"I main: fcn_node \S+ starting")


@dataclass
class Node:
    """Node A running in QEMU, the host's end of its UART1 and the ELF it runs."""
    board: qemu.Board
    link: socket.socket
    image: elf.ElfFile
    work: Path

    def counts(self) -> dict[str, int]:
        return cm3node.read_can_stats(self.board, self.image, self.work / "stats.bin")


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _drain(link: socket.socket, path: Path) -> None:
    """The node's bytes into `path` until the connection ends."""
    with path.open("wb") as out:
        while True:
            try:
                data = link.recv(65536)
            except OSError:
                return
            if not data:
                return
            out.write(data)


@pytest.fixture(scope="module")
def node(target_build, artifacts_root):
    """Node A with UART1 connected to the test (see the module's text), started; killed after
    the module's tests."""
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
    with listener, board:
        link, _ = listener.accept()
        drain = threading.Thread(target=_drain, args=(link, work / "uart1.bin"), daemon=True)
        drain.start()
        try:
            started = board.wait_for(STARTED, WAIT_S)
            if started.ended != "matched":
                pytest.fail(f"node A did not start ({started.ended}); see {work}/uart0.log\n"
                            f"{_tail(started.uart0)}", pytrace=False)
            yield Node(board, link, elf.read(target_build["node_a.elf"]), work)
        finally:
            board.kill()
            link.close()
            drain.join(timeout=10)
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


def _check_ran_without_a_reset(node: Node) -> None:
    console = node.board.uart0()
    path = node.work / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"a reset; see {path}\n{_tail(console)}"
    assert len(_NODE_START.findall(console)) == 1, f"see {path}"
    assert "FATAL" not in console, f"see {path}\n{_tail(console)}"


def test_frame_in_packets_written_to_uart1_are_each_counted_once(node):
    before = node.counts()
    frames = _frames(FRAMES)
    node.link.sendall(b"".join(canmirror.encode_frame_in(frame) for frame in frames))

    change = _counts_once(node, before, lambda c: c["link_rx_packets"] + c["link_bad"] >= FRAMES)

    # A reset first: it would make the counts' change meaningless.
    _check_ran_without_a_reset(node)
    assert (change["link_rx_packets"], change["link_bad"]) == (FRAMES, 0), change


def test_bad_blocks_are_counted_as_bad_and_the_packets_after_them_still_decode(node):
    before = node.counts()
    bad = _bad_blocks()
    good = [canmirror.encode_frame_in(frame) for frame in _frames(len(bad))]
    # Each bad block followed by a good packet: a bad block must not take the next one with it.
    # Two empty blocks (lone delimiters) at the start: neither a packet nor bad.
    data = b"\0\0" + b"".join(block + packet for block, packet in zip(bad, good))
    node.link.sendall(data)

    change = _counts_once(node, before,
                          lambda c: c["link_rx_packets"] + c["link_bad"] >= len(bad) + len(good))

    _check_ran_without_a_reset(node)
    assert (change["link_rx_packets"], change["link_bad"]) == (len(good), len(bad)), change
