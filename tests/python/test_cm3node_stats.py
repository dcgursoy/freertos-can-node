# SPDX-License-Identifier: MIT
"""fcn_tools.cm3node.read_can_stats() against a fake ELF and board: the words of cm3_can.c's
s_stats by name, and an ELF whose struct has another size refused (cm3_can.h only appends words,
and a word appended without a name here would otherwise be read as nothing, or misread). The
target test tests/target/test_link_cm3.py reads them out of a real guest. Then read_can_status()
and read_update_monitor(): each member at the offset the arm-none-eabi build gives it (as
gdb-multiarch's `ptype /o` printed them for node B, one-byte enums), and a symbol of another
size refused; tests/target/test_update_cm3.py reads both out of a real guest."""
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


def _symbol(name, value, size, kind, bind=elf.STB_LOCAL):
    return elf.Symbol(name, value, size, kind, bind, 0)


def _image_of(source: str, name: str, size: int) -> SimpleNamespace:
    """The symbols of an ELF in which `source`'s local `name` has `size` bytes at ADDRESS."""
    return SimpleNamespace(symbols=(
        _symbol("other.c", 0, 0, elf.STT_FILE),
        _symbol(name, 0x20000000, size, elf.STT_OBJECT),
        _symbol(source, 0, 0, elf.STT_FILE),
        _symbol(name, ADDRESS, size, elf.STT_OBJECT),
    ))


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


def test_the_published_can_status_is_read_by_its_members(tmp_path):
    data = bytearray(12)
    data[0] = 1                                   # state: PLAT_CAN_ERROR_PASSIVE
    struct.pack_into("<HH", data, 2, 128, 7)      # tec, rec
    struct.pack_into("<I", data, 8, 3)            # rx_fifo_overruns
    status = cm3node.read_can_status(FakeBoard(bytes(data)),
                                     _image_of("cm3_can.c", "s_status", 12), tmp_path / "s.bin")
    assert status == {"state": "passive", "tec": 128, "rec": 7, "rx_fifo_overruns": 3}
    data[0] = 2
    status = cm3node.read_can_status(FakeBoard(bytes(data)),
                                     _image_of("cm3_can.c", "s_status", 12), tmp_path / "s.bin")
    assert status["state"] == "busoff"
    with pytest.raises(cm3node.NodeImageError, match="s_status has 16 bytes"):
        cm3node.read_can_status(FakeBoard(bytes(16)), _image_of("cm3_can.c", "s_status", 16),
                                tmp_path / "s.bin")


def test_the_update_monitor_is_read_by_its_members(tmp_path):
    data = bytearray(96)
    data[0] = 1                                                # have_handoff
    data[4:16] = bytes(range(1, 13))                           # the hand-off
    data[16] = 3                                               # state: CONFIRMED
    struct.pack_into("<6I", data, 20, 50, 49, 2, 161, 160, 7)  # periods_needed .. bus_off_count
    data[44] = 5                                               # confirm_status
    struct.pack_into("<4I", data, 48, 1, 104, 3, 103)          # unsupervised .. unacked
    struct.pack_into("<3Q", data, 64, 2**33 + 5, 900, 11)      # tx_acked, window_, fewest_acked
    data[88] = 1                                               # by_routine
    monitor = cm3node.read_update_monitor(FakeBoard(bytes(data)),
                                          _image_of("app.c", "s_update", 96), tmp_path / "m.bin")
    assert monitor == {
        "have_handoff": True, "handoff": bytes(range(1, 13)), "state": "CONFIRMED",
        "periods_needed": 50, "healthy_periods": 49, "window_restarts": 2, "periods": 161,
        "requested_period": 160, "bus_off_count": 7, "confirm_status": 5,
        "unsupervised_periods": 1, "not_active_periods": 104, "bus_off_periods": 3,
        "unacked_periods": 103, "tx_acked": 2**33 + 5, "window_acked": 900, "fewest_acked": 11,
        "by_routine": True}
    assert not (tmp_path / "m.bin").exists()
    with pytest.raises(cm3node.NodeImageError, match="s_update has 112 bytes"):
        cm3node.read_update_monitor(FakeBoard(bytes(112)), _image_of("app.c", "s_update", 112),
                                    tmp_path / "m.bin")
