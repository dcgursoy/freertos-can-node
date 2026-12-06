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
test's own listener (fcn_tools.qemu.uart1_socket(); no bridge), as test_link_cm3.py's listener
cases run it: the shipped node (<build>/node) and the variant built with
FCN_CM3_FAULT_RX_CLEAR_LATE, the clear moved after the loop (tests/cm3/CMakeLists.txt,
<build>/test-node). Each start first opens the link's epoch (cm3_can.h, THE EPOCH), since before
its SYNC the node's gate drops every packet into rx_before_sync and counts none in
link_rx_packets: a thread reads the node's bytes into uart1.bin and decodes them
(test_link_cm3.Uart1Reader), the test writes SYNC with the nonce of the node's first ONLINE and
waits until the node is synced. A round then writes FRAMES FRAME_IN packets in one go and waits
until the node's counts (cm3node.read_can_stats()) have taken them all in or UART1 shows the
stall. Each look, in the SYNC's wait and in a round's, stops the CPU, so the counts and the
registers agree with each other.

The SYNC's own bytes meet the same race: a variant that stalls before it is synced has stalled in
a round that counted no packet (no FRAME_IN is written then), never an error. The shipped node
must be synced at every start. Where the race falls is QEMU's and the host's, not the node's, and
a start of QEMU can go a long way without it: on a laptop at a load average of 11-16, before the
node delivered the frames it received to its CAN driver, of 70 synced starts of the variant 31
stalled at the SYNC, 35 in the first round, 2 in the second and 2 in the third; at 16-22, before
the link had its epoch (the rounds then written with no SYNC first), of 70 starts 66 stalled in
the first round, 2 in the second, 1 in the sixth, and 1 not in ten. So the variant gets up to
STARTS starts of up to ROUNDS rounds each and must stall at its SYNC or in one round, counting
fewer than FRAMES there. The shipped node runs all STARTS starts of ROUNDS rounds and must count
every packet of each round. QEMU runs without -icount: no time here is a figure,
and a wait is for an outcome, with a timeout far above what it needs. The consoles, uart1.bin
files and QEMU's logs are in the artifacts directory, one directory per start.
"""
from __future__ import annotations

import os
import re
import socket
import struct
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

from test_link_cm3 import Uart1Reader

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
    active). `synced` False is the start's SYNC that the node did not take in: no packet was
    written, and none counted."""
    packets: int
    bad: int
    stalled: bool
    synced: bool = True


#: A round in which every packet was counted and UART1 did not stall.
FULL = Round(FRAMES, 0, False)


@dataclass
class Node:
    """A node build running in QEMU, the host's end of its UART1 and the ELF it runs."""
    board: qemu.Board
    link: socket.socket
    image: elf.ElfFile
    work: Path
    uart1: Uart1Reader

    def counts(self) -> dict[str, int]:
        return cm3node.read_can_stats(self.board, self.image, self.work / "stats.bin")

    def look(self) -> tuple[dict[str, int], bool]:
        """The counts, and whether UART1 has stalled, read together on the stopped CPU, which
        runs again afterwards."""
        self.board.stop()
        try:
            return self.counts(), self.stalled()
        finally:
            self.board.cont()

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


@contextmanager
def _node(boot: Path, payload: Path, program: Path, work: Path) -> Iterator[Node]:
    """`payload` (node A or its variant) adopted from factory state, started, with UART1
    connected to the test and read by a thread of its own (so that the node's sends never wait);
    killed at the end."""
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
        uart1 = Uart1Reader(link, work / "uart1.bin")
        try:
            started = board.wait_for(STARTED, WAIT_S)
            if started.ended != "matched":
                pytest.fail(f"the node did not start ({started.ended}); see {work}/uart0.log\n"
                            f"{_tail(started.uart0)}", pytrace=False)
            yield Node(board, link, elf.read(program), work, uart1)
        finally:
            board.kill()
            link.close()
            uart1.join()
    flash.unlink(missing_ok=True)


def _frames() -> list[can.Message]:
    """FRAMES frames of 8 bytes, zero bytes among them (COBS's work). The node delivers them to
    its CAN driver; of their identifiers it consumes only 0x6F0 (i = 48), the tester's ping, which
    it answers on UART1 (Uart1Reader drains it); the others count as unhandled."""
    return [can.Message(arbitration_id=(i * 37) & 0x7FF, is_extended_id=False,
                        data=bytes((i + k) & 0xFF for k in range(8))) for i in range(FRAMES)]


def _sync(node: Node) -> Round | None:
    """The epoch, from the host's end: SYNC with the nonce of the node's first ONLINE, then wait
    until the node is synced (None) or UART1 has stalled or WAIT_S passes (a round with
    `synced` False, which wrote and counted no packet)."""
    onlines = node.uart1.wait_onlines(1, WAIT_S)
    if not onlines:
        pytest.fail(f"the node sent no ONLINE in {WAIT_S} s; see {node.work}/uart1.bin",
                    pytrace=False)
    node.link.sendall(canmirror.encode_sync(onlines[0]))
    deadline = time.monotonic() + WAIT_S
    while True:
        counts, stalled = node.look()
        if counts["link_synced"] >= 1:
            return None
        if stalled or time.monotonic() >= deadline:
            return Round(0, 0, stalled, synced=False)
        time.sleep(0.05)


def _round(node: Node) -> Round:
    """Write FRAMES packets and wait until all are counted or UART1 has stalled (or WAIT_S
    passes); the outcome as the stopped guest shows it. The CPU runs again afterwards."""
    before = node.counts()
    node.link.sendall(b"".join(canmirror.encode_frame_in(frame) for frame in _frames()))
    deadline = time.monotonic() + WAIT_S
    while True:
        now, stalled = node.look()
        packets = now["link_rx_packets"] - before["link_rx_packets"]
        bad = now["link_bad"] - before["link_bad"]
        if packets + bad >= FRAMES or stalled or time.monotonic() >= deadline:
            return Round(packets, bad, stalled)
        time.sleep(0.05)


def _outcomes(rounds: list[Round]) -> list[str | tuple[int, bool]]:
    """A start's rounds for the log: (packets, stalled) each, or what became of its SYNC."""
    return [(r.packets, r.stalled) if r.synced
            else ("stalled at the SYNC" if r.stalled else "SYNC not taken in") for r in rounds]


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
    """One start of QEMU: the SYNC, then up to ROUNDS rounds, ending at the first that is not
    FRAMES packets counted without a stall; a SYNC not taken in is the only round. Its files in
    `work`."""
    work.mkdir(parents=True, exist_ok=True)
    with _node(boot, payload, program, work) as node:
        unsynced = _sync(node)
        if unsynced is not None:
            rounds = [unsynced]
        else:
            rounds = []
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
        print(f"shipped node, start {start}: {_outcomes(rounds)}")
        assert rounds == [FULL] * ROUNDS, (start, rounds)


def test_the_variant_clearing_after_its_reads_stalls_with_a_byte_held(target_build, workdir):
    starts = []
    for start in range(1, STARTS + 1):
        starts.append(_start(target_build["boot"], _variant(".bin"), _variant(".elf"),
                             workdir / f"start{start}"))
        # The harness's fact, host-dependent: in which round the race fell, and where in it.
        print(f"variant {FAULT}, start {start}: {_outcomes(starts[-1])}")
        if starts[-1][-1] != FULL:
            break
    stalled = starts[-1][-1]
    assert stalled.stalled, (f"the variant did not stall in {STARTS} starts of {ROUNDS} rounds "
                             f"of {FRAMES}: {starts}")
    assert stalled.packets < FRAMES and stalled.bad == 0, starts
