# SPDX-License-Identifier: MIT
"""fcn_tools.cm3node.read_can_stats() against a fake ELF and board: the words of cm3_can.c's
s_stats by name, and an ELF whose struct has another size refused (cm3_can.h only appends words,
and a word appended without a name here would otherwise be read as nothing, or misread). The
target test tests/target/test_link_cm3.py reads them out of a real guest."""
from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from fcn_tools import cm3node, elf

ADDRESS = 0x20000100


class FakeBoard:
    """memsave() of a guest whose RAM at ADDRESS holds `data`."""

    def __init__(self, data: bytes):
        self.data = data

    def memsave(self, addr: int, size: int, path: str | Path) -> bytes:
        assert addr == ADDRESS
        Path(path).write_bytes(self.data[:size])
        return self.data[:size]


def _image(size: int) -> SimpleNamespace:
    """The symbols of an ELF in which cm3_can.c's s_stats has `size` bytes, after another
    file's s_stats (found among its own file's locals, not the first of its name)."""
    def symbol(name, value, size, kind, bind=elf.STB_LOCAL):
        return elf.Symbol(name, value, size, kind, bind, 0)

    return SimpleNamespace(symbols=(
        symbol("cm3_log_ring.c", 0, 0, elf.STT_FILE),
        symbol("s_stats", 0x20000000, 16, elf.STT_OBJECT),
        symbol("cm3_can.c", 0, 0, elf.STT_FILE),
        symbol("s_stats", ADDRESS, size, elf.STT_OBJECT),
    ))


def test_every_word_is_read_by_its_name(tmp_path):
    words = list(range(11, 11 + len(cm3node.CAN_STATS)))
    board = FakeBoard(struct.pack(f"<{len(words)}I", *words))
    stats = cm3node.read_can_stats(board, _image(4 * len(words)), tmp_path / "scratch.bin")
    assert stats == dict(zip(cm3node.CAN_STATS, words))
    assert stats["link_rx_packets"] == 15 and stats["link_bad"] == 16
    # The receive FIFO's words, appended after the link's (cm3_can.h's order).
    assert (stats["rx_delivered"], stats["rx_fifo_overruns"], stats["rx_irqs"]) == (20, 21, 22)
    # The flush at a reset's, appended after those.
    assert (stats["wire_tx_drained_at_reset"], stats["wire_tx_cut_at_reset"]) == (23, 24)
    # The controller model's words, appended after those (cm3_can.h's order).
    assert (stats["model_tx_frames"], stats["timer_wakeups"]) == (25, 31)
    # The model's receive counts and the receive interrupt's deliveries, appended after those
    # (cm3_can.h's order).
    assert (stats["model_rx_frames"], stats["wire_overruns"], stats["rx_lost_fault"],
            stats["link_rx_delivered"]) == (32, 33, 34, 35)
    # The simulation's counts and the model's bus-off count, appended after those (cm3_can.h's
    # order).
    assert (stats["sim_applied"], stats["sim_refused"], stats["bus_off_events"]) == (36, 37, 38)
    assert not (tmp_path / "scratch.bin").exists()


@pytest.mark.parametrize("words", [len(cm3node.CAN_STATS) - 1, len(cm3node.CAN_STATS) + 1])
def test_a_struct_of_another_size_is_refused(tmp_path, words):
    board = FakeBoard(bytes(4 * words))
    with pytest.raises(cm3node.NodeImageError, match="s_stats has"):
        cm3node.read_can_stats(board, _image(4 * words), tmp_path / "scratch.bin")
