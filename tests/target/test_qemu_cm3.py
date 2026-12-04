# SPDX-License-Identifier: MIT
"""fcn_tools.qemu's UART1 as a TCP client (qemu.uart1_socket()), against QEMU itself: the
arguments a listener on the host (the CAN bridge) gives the board. QEMU accepts them, connects
while it starts and then runs the guest; with nothing listening it does not start at all, so a
missing listener is a loud failure, never a run whose wire goes nowhere. Also Board.cont()
after stop().

The guest is the bootloader on an erased flash: it halts at once, which is all these need.
Nothing here is timed (QEMU runs without -icount).
"""
from __future__ import annotations

import socket

import pytest

from fcn_tools import flash as flash_format
from fcn_tools import qemu

pytestmark = [pytest.mark.target, pytest.mark.timeout(120)]

#: Far above what QEMU's start and the bootloader's halt need; never a figure.
WAIT_S = 30.0
HALTED = "boot: halted until a power-off"


def _board(board, target_build, port: int) -> qemu.Board:
    """A qemu.Board of the bootloader on an erased flash, UART1 a client of 127.0.0.1:`port`."""
    board.flash.write_bytes(b"\xff" * flash_format.SIZE)
    return qemu.Board(target_build["boot"], board.flash, board.dir / "run",
                      uart1=qemu.uart1_socket(port))


def test_uart1_connects_to_a_listener_and_the_guest_runs(board, target_build):
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(WAIT_S)
    with listener, _board(board, target_build, listener.getsockname()[1]) as running:
        conn, _ = listener.accept()
        with conn:
            assert running.wait_for(HALTED, WAIT_S).ended == "matched", running.uart0()
            running.stop()
            with running.qmp() as q:
                assert q.execute("query-status")["running"] is False
            running.cont()
            with running.qmp() as q:
                assert q.execute("query-status")["running"] is True
    # The board leaves UART1's file to the other end.
    assert not (board.dir / "run" / "uart1.bin").exists()


def test_without_a_listener_qemu_does_not_start(board, target_build):
    # Bound but not listening: the port refuses a connection and no one else can take it.
    holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    holder.bind(("127.0.0.1", 0))
    with holder, _board(board, target_build, holder.getsockname()[1]) as refused:
        result = refused.wait_for(HALTED, WAIT_S)
    assert (result.ended, result.uart0) == ("exited", ""), result.uart0
    assert result.returncode not in (None, 0)
    log = (board.dir / "run" / "qemu.log").read_text()
    assert "Failed to connect" in log and "Connection refused" in log, log
