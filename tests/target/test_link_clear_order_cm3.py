# SPDX-License-Identifier: MIT
"""The order of UART1's receive interrupt (platform/cm3/cm3_can.c, UART1_RX_Handler) as a
regression check: the rule "clear INTSTATUS.RX first, then read DATA while STATE.RXFULL" keeps
the link alive, and the other order stalls it for good.

QEMU 8.2.2's model of the UART (cm3_regs.h, The interrupts) holds the interrupt line at INTSTATUS.RX
and takes the next byte from its character device only once DATA has been read. A handler that
clears INTSTATUS.RX after its loop wipes the flag of a byte that arrived between its last read of
STATE and the clear: that byte stays in DATA (RXFULL set), the line stays low, IRQ 2 is neither
pending nor active, and nothing ever reads DATA again. With the CPU stopped that state cannot change
(the model takes no byte while RXFULL is set, and only the handler reads DATA), so seeing it once is
the stall, not a moment of it. A handler that clears first never shows it: a byte that arrives after
the clear sets INTSTATUS.RX again, and one held in DATA with the flag clear means the handler is
running between its clear and its read, with IRQ 2 active.

Two builds of node A, each adopted from lib/boot's factory state with UART1 a TCP client of the
test's own listener (fcn_tools.qemu.uart1_socket(); no bridge), as test_link_cm3.py's first case
runs it: the shipped node (<build>/node) and the variant built with FCN_CM3_FAULT_RX_CLEAR_LATE,
the clear moved after the loop (tests/cm3/CMakeLists.txt, <build>/test-node). A round writes
FRAMES FRAME_IN packets in one go and waits, with the CPU stopped at each look, until the
node's counts (cm3node.read_can_stats()) have taken them all in or UART1 shows the stall. Each
look stops the CPU, so the counts and the registers agree with each other.

Where the race falls is QEMU's and the host's, not the node's, and a start of QEMU can go a long
way without it: on a laptop at a load average of 16-22, of 70 starts of the variant 66 stalled in
the first round, 2 in the second, 1 in the sixth, and 1 not in ten rounds. So the variant gets up
to STARTS starts of up to ROUNDS rounds each and must stall in one round, counting fewer than
FRAMES there. The shipped node runs all STARTS starts of ROUNDS rounds and must count every
packet of each round. QEMU runs without -icount: no time here is a figure, and a wait is for an
outcome, with a timeout far above what it needs. The consoles, uart1.bin files and QEMU's logs
are in the artifacts directory, one directory per start.
"""
from __future__ import annotations

import os
import re
import socket
import struct
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import can
import pytest

from fcn_tools import canmirror, cm3node, elf, paths, qemu
from fcn_tools import flash as flash_format
from fcn_tools import image as image_format

pytestmark = [pytest.mark.target, pytest.mark.timeout(300)]

#: How long a wait for the node's start or for a round's outcome may take: far above what it
#: needs (well under a second for a round on a laptop); never a figure.
WAIT_S = 90.0
#: The node's line after cm3_can_start(), whose receiver is on from then (node_main_cm3.c).
STARTED = r"I main: scheduler starting"
#: FRAME_IN packets per round, written in one go (1,000 B, which the socket holds whole).
FRAMES = 50
#: Rounds per start, and starts of QEMU per build: the variant must stall in one round of one
#: start (see the module's text).
ROUNDS = 10
STARTS = 3
#: The fault of the variant (tests/cm3/CMakeLists.txt, paths.cm3_fault_node()).
FAULT = "rx_clear_late"

# UART1 and the NVIC of mps2-an385, as platform/cm3/cm3_regs.h defines them. Read with QMP
# memsave, which reads a device register as the CPU would: never DATA, whose read takes the byte.
UART1_STATE = 0x40005004
UART1_INTSTATUS = 0x4000500C
STATE_RXFULL = 0x02
INTSTATUS_RX = 0x02
NVIC_ISPR0 = 0xE000E200
NVIC_IABR0 = 0xE000E300
IRQ2_UART1_RX = 0x04

_BOOT_START = re.compile(r"I boot: fcn_boot \S+ starting: reset cause (\w+)")
_NODE_START = re.compile(r"I main: fcn_node \S+ starting")


@dataclass(frozen=True)
class Round:
    """One round's outcome on the stopped guest: the change of the counts, and whether UART1
    showed the stall (a byte held in DATA, INTSTATUS.RX clear, IRQ 2 neither pending nor
    active)."""
    packets: int
    bad: int
    stalled: bool


#: A round in which every packet was counted and UART1 did not stall.
FULL = Round(FRAMES, 0, False)


@dataclass
class Node:
    """A node build running in QEMU, the host's end of its UART1 and the ELF it runs."""
    board: qemu.Board
    link: socket.socket
    image: elf.ElfFile
    work: Path

    def counts(self) -> dict[str, int]:
        return cm3node.read_can_stats(self.board, self.image, self.work / "stats.bin")

    def word(self, address: int) -> int:
        scratch = self.work / "word.bin"
        (value,) = struct.unpack("<I", self.board.memsave(address, 4, scratch))
        scratch.unlink()
        return value

    def stalled(self) -> bool:
        """UART1's receive side is dead for good (module text). Only on a stopped CPU."""
        held = (self.word(UART1_STATE) & STATE_RXFULL) != 0
        flagged = (self.word(UART1_INTSTATUS) & INTSTATUS_RX) != 0
        irq = ((self.word(NVIC_ISPR0) | self.word(NVIC_IABR0)) & IRQ2_UART1_RX) != 0
        return held and not flagged and not irq


def _tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _drain(link: socket.socket, path: Path) -> None:
    """The node's bytes into `path` until the connection ends, so that its sends never wait."""
    with path.open("wb") as out:
        while True:
            try:
                data = link.recv(65536)
            except OSError:
                return
            if not data:
                return
            out.write(data)


@contextmanager
def _node(boot: Path, payload: Path, program: Path, work: Path) -> Iterator[Node]:
    """`payload` (node A or its variant) adopted from factory state, started, with UART1
    connected to the test; killed at the end."""
    if not qemu.available():
        message = f"{qemu.QEMU} not found (install it: apt install qemu-system-arm)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    flash = work / "flash.bin"
    packed = image_format.pack(payload.read_bytes(), image_format.parse_version("1.0.0"),
                               image_format.TARGETS["mps2-an385"])
    flash.write_bytes(flash_format.factory_state({0: packed}))
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(WAIT_S)
    board = qemu.Board(boot, flash, work, uart1=qemu.uart1_socket(listener.getsockname()[1]))
    with listener, board:
        link, _ = listener.accept()
        drain = threading.Thread(target=_drain, args=(link, work / "uart1.bin"), daemon=True)
        drain.start()
        try:
            started = board.wait_for(STARTED, WAIT_S)
            if started.ended != "matched":
                pytest.fail(f"the node did not start ({started.ended}); see {work}/uart0.log\n"
                            f"{_tail(started.uart0)}", pytrace=False)
            yield Node(board, link, elf.read(program), work)
        finally:
            board.kill()
            link.close()
            drain.join(timeout=10)
    flash.unlink(missing_ok=True)


def _frames() -> list[can.Message]:
    """FRAMES frames of 8 bytes, zero bytes among them (COBS's work)."""
    return [can.Message(arbitration_id=(i * 37) & 0x7FF, is_extended_id=False,
                        data=bytes((i + k) & 0xFF for k in range(8))) for i in range(FRAMES)]


def _round(node: Node) -> Round:
    """Write FRAMES packets and wait until all are counted or UART1 has stalled (or WAIT_S
    passes); the outcome as the stopped guest shows it. The CPU runs again afterwards."""
    before = node.counts()
    node.link.sendall(b"".join(canmirror.encode_frame_in(frame) for frame in _frames()))
    deadline = time.monotonic() + WAIT_S
    while True:
        node.board.stop()
        try:
            now = node.counts()
            stalled = node.stalled()
        finally:
            node.board.cont()
        packets = now["link_rx_packets"] - before["link_rx_packets"]
        bad = now["link_bad"] - before["link_bad"]
        if packets + bad >= FRAMES or stalled or time.monotonic() >= deadline:
            return Round(packets, bad, stalled)
        time.sleep(0.05)


def _check_ran_without_a_reset(node: Node) -> None:
    console = node.board.uart0()
    path = node.work / "uart0.log"
    assert _BOOT_START.findall(console) == ["POWER_ON"], f"a reset; see {path}\n{_tail(console)}"
    assert len(_NODE_START.findall(console)) == 1, f"see {path}"
    assert "FATAL" not in console, f"see {path}\n{_tail(console)}"


def _variant(suffix: str) -> Path:
    path = paths.cm3_fault_node(FAULT, suffix)
    if not path.exists():
        message = f"{path} not found (build it with scripts/test-target.sh)"
        if os.environ.get("FCN_REQUIRE_TARGET", "0") == "1":
            pytest.fail(f"{message}; FCN_REQUIRE_TARGET=1 makes that a failure", pytrace=False)
        pytest.skip(message)
    return path


def _start(boot: Path, payload: Path, program: Path, work: Path) -> list[Round]:
    """One start of QEMU: up to ROUNDS rounds, ending at the first that is not FRAMES packets
    counted without a stall. Its files in `work`."""
    work.mkdir(parents=True, exist_ok=True)
    rounds = []
    with _node(boot, payload, program, work) as node:
        for _ in range(ROUNDS):
            rounds.append(_round(node))
            if rounds[-1] != FULL:
                break
        _check_ran_without_a_reset(node)
    return rounds


def test_the_shipped_node_clearing_first_counts_every_packet_of_every_round(target_build,
                                                                            workdir):
    for start in range(1, STARTS + 1):
        rounds = _start(target_build["boot"], target_build["node_a"],
                        target_build["node_a.elf"], workdir / f"start{start}")
        print(f"shipped node, start {start}: {[(r.packets, r.stalled) for r in rounds]}")
        assert rounds == [FULL] * ROUNDS, (start, rounds)


def test_the_variant_clearing_after_its_reads_stalls_with_a_byte_held(target_build, workdir):
    starts = []
    for start in range(1, STARTS + 1):
        starts.append(_start(target_build["boot"], _variant(".bin"), _variant(".elf"),
                             workdir / f"start{start}"))
        # The harness's fact, host-dependent: in which round the race fell, and where in it.
        print(f"variant {FAULT}, start {start}: {[(r.packets, r.stalled) for r in starts[-1]]}")
        if starts[-1][-1] != FULL:
            break
    stalled = starts[-1][-1]
    assert stalled.stalled, (f"the variant did not stall in {STARTS} starts of {ROUNDS} rounds "
                             f"of {FRAMES}: {starts}")
    assert stalled.packets < FRAMES and stalled.bad == 0, starts
