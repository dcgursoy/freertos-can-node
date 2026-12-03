# SPDX-License-Identifier: MIT
"""fcn_tools.canmirror, the reader of the CAN mirror of the Cortex-M3 build (UART1), without
QEMU: COBS both ways, against packets the node's own encoder (platform/cm3/cm3_can.c) wrote in
a QEMU run of node A, and every block the reader must refuse rather than turn into a frame. The
mirror of a running node is decoded in tests/target/test_node_cm3.py."""
from __future__ import annotations

import can
import pytest

from fcn_tools import canmirror, e2e
from fcn_tools.decode import Decoder

# Packets as cm3_can.c wrote them to UART1 in a QEMU run of node A (adopted from slot A, the
# first second of the run), without their delimiter, and the frames they carry. They were
# written by the C encoder, so the tests below check the Python reader and encoder against it.
GOLDEN = [
    # BMS_PackStatus, E2E-protected, counter 0
    ("030120010102080101029702c3048173190257", 0x020, "9700c30081731900"),
    # BMS_Heartbeat: PeriodCounter 1, TickCount 2^32 - 19,990 (the tick wraps 20 s in)
    ("0301300101020801010201010106eab1ffff53", 0x030, "01000000eab1ffff"),
    # BMS_TaskStats of task 0
    ("02010206010208010105706303fc01010102d4", 0x600, "706303fc00000000"),
    # BMS_NodeInfo: slot A, POWER_ON
    ("04011006010208010101020101020101010289", 0x610, "0001000001000000"),
    # BMS_BootInfo: CONFIRMED
    ("040111060102080101040118010101010102be", 0x611, "0118010000000000"),
]


def wire(block_hex: str) -> bytes:
    return bytes.fromhex(block_hex) + b"\x00"


def message(frame_id: int, data: bytes, **kwargs) -> can.Message:
    return can.Message(arbitration_id=frame_id, is_extended_id=False, dlc=len(data), data=data,
                       **kwargs)


# ------------------------------------------------------------------------------- the CRC


def test_the_crc_is_crc8_sae_j1850_with_its_check_value():
    # The catalogue's check value of CRC-8/SAE-J1850 over "123456789" (lib/crc's too).
    assert canmirror.crc8(b"123456789") == 0x4B
    assert canmirror.crc8(b"123456789") == e2e.crc_calculate_crc8(b"123456789", 0, True)


# ----------------------------------------------------------------------------------- COBS


@pytest.mark.parametrize("data, encoded", [
    (b"\x00", b"\x01\x01"),
    (b"\x00\x00", b"\x01\x01\x01"),
    (b"\x11\x22\x00\x33", b"\x03\x11\x22\x02\x33"),
    (b"\x11\x22\x33\x44", b"\x05\x11\x22\x33\x44"),
    (b"\x11\x00\x00\x00", b"\x02\x11\x01\x01\x01"),
    (bytes(range(1, 255)), b"\xff" + bytes(range(1, 255)) + b"\x01"),
])
def test_cobs_both_ways_on_the_papers_examples(data, encoded):
    assert canmirror.cobs_encode(data) == encoded
    assert canmirror.cobs_decode(encoded) == data
    assert b"\x00" not in encoded


@pytest.mark.parametrize("block", [b"", b"\x05\x11\x22", b"\x02\x11\x00\x01", b"\x00"])
def test_cobs_refuses_a_block_that_encodes_nothing(block):
    with pytest.raises(ValueError):
        canmirror.cobs_decode(block)


# ---------------------------------------------------------------------- the node's packets


@pytest.mark.parametrize("block_hex, frame_id, data_hex", GOLDEN)
def test_a_packet_of_the_node_decodes_and_encodes_back(block_hex, frame_id, data_hex):
    block = bytes.fromhex(block_hex)
    assert len(block) + 1 == canmirror.WIRE_LEN
    frame = canmirror.decode_packet(block)
    assert frame.arbitration_id == frame_id
    assert not frame.is_extended_id and not frame.is_remote_frame
    assert bytes(frame.data) == bytes.fromhex(data_hex)
    # The Python encoder writes what the node's writes.
    assert canmirror.encode_frame(frame) == wire(block_hex)


def test_the_frames_go_to_the_dbc_decoder_and_its_e2e_check():
    mirror = canmirror.read(b"".join(wire(block) for block, _, _ in GOLDEN))
    decoder = Decoder()
    decoded = [decoder.decode(frame) for frame in mirror.frames]
    assert [frame.name for frame in decoded] == [
        "BMS_PackStatus", "BMS_Heartbeat", "BMS_TaskStats", "BMS_NodeInfo", "BMS_BootInfo"]
    assert decoded[0].e2e is not None and decoded[0].e2e.status == e2e.Status.OK
    assert decoded[1].signals["PeriodCounter"] == 1
    assert decoded[3].signals["ActiveSlot"] == "A"
    assert decoded[3].signals["ResetCause"] == "POWER_ON"
    assert decoded[4].signals["BootMode"] == "CONFIRMED"


def test_a_stream_keeps_the_order_and_numbers_the_frames():
    frames = [message(0x100 + i, bytes([i] * (i % 9))) for i in range(40)]
    mirror = canmirror.read(b"".join(canmirror.encode_frame(frame) for frame in frames))
    assert mirror.bad == [] and mirror.tail_bytes == 0
    assert [(m.arbitration_id, bytes(m.data)) for m in mirror.frames] == [
        (m.arbitration_id, bytes(m.data)) for m in frames]
    # No time on the wire: the timestamp is the position.
    assert [m.timestamp for m in mirror.frames] == [float(i) for i in range(40)]


def test_extended_and_remote_frames_keep_their_flags():
    extended = can.Message(arbitration_id=0x1ABCDE01, is_extended_id=True, dlc=2, data=b"\x01\x02")
    remote = can.Message(arbitration_id=0x123, is_extended_id=False, is_remote_frame=True, dlc=4)
    mirror = canmirror.read(canmirror.encode_frame(extended) + canmirror.encode_frame(remote))
    assert mirror.bad == []
    first, second = mirror.frames
    assert first.is_extended_id and first.arbitration_id == 0x1ABCDE01
    assert bytes(first.data) == b"\x01\x02"
    assert second.is_remote_frame and second.dlc == 4 and bytes(second.data) == b""


# ---------------------------------------------------------------------- what is refused


def corrupt(block_hex: str, change) -> bytes:
    """GOLDEN's packet with `change` applied to it before encoding, the CRC made again unless
    `change` returns it with its own."""
    packet = bytearray(canmirror.cobs_decode(bytes.fromhex(block_hex)))
    change(packet)
    return canmirror.cobs_encode(bytes(packet)) + b"\x00"


def recrc(packet: bytearray) -> None:
    packet[-1] = canmirror.crc8(bytes(packet[:-1]))


@pytest.mark.parametrize("change, reason", [
    (lambda p: p.__setitem__(9, p[9] ^ 0x01), "CRC"),                     # a data bit flipped
    (lambda p: (p.__setitem__(0, 0x02), recrc(p)), "packet type"),
    (lambda p: (p.__setitem__(5, 9), recrc(p)), "not a valid frame"),     # length 9
    (lambda p: (p.__setitem__(6, 1), recrc(p)), "not a valid frame"),     # padding not zero
    (lambda p: (p.__setitem__(4, 0x20), recrc(p)), "not a valid frame"),  # error frame flag
    (lambda p: (p.__setitem__(1, 0x00), p.__setitem__(2, 0x08), recrc(p)),
     "not a valid frame"),                                                # base id 0x800
    (lambda p: p.append(0x55), "19 bytes decoded"),
])
def test_a_bad_packet_is_counted_never_a_frame(change, reason):
    good = wire(GOLDEN[1][0])
    data = good + corrupt(GOLDEN[0][0], change) + good
    mirror = canmirror.read(data)
    assert len(mirror.frames) == 2
    assert len(mirror.bad) == 1
    assert mirror.bad[0].offset == len(good)
    assert reason in mirror.bad[0].reason


def test_a_packet_cut_by_a_reset_spoils_one_block_only():
    # A reset of the board stops UART1 mid-packet; the next start's first packet follows with
    # no delimiter in between, so one block holds both pieces.
    first, second, third = (wire(block) for block, _, _ in GOLDEN[:3])
    data = first + second[:7] + third + wire(GOLDEN[3][0])
    mirror = canmirror.read(data)
    assert [m.arbitration_id for m in mirror.frames] == [0x020, 0x610]
    assert len(mirror.bad) == 1 and mirror.bad[0].offset == len(first)


def test_the_tail_a_power_off_cut_short_is_not_bad():
    data = wire(GOLDEN[0][0]) + wire(GOLDEN[1][0])[:11]
    mirror = canmirror.read(data)
    assert len(mirror.frames) == 1 and mirror.bad == [] and mirror.tail_bytes == 11
    assert canmirror.read(b"").frames == [] and canmirror.read(b"\x03\x01").tail_bytes == 2


def test_a_reader_that_starts_mid_stream_resynchronises_at_a_delimiter():
    data = wire(GOLDEN[0][0])[9:] + b"\x00" + wire(GOLDEN[1][0])
    mirror = canmirror.read(data)
    assert [m.arbitration_id for m in mirror.frames] == [0x030]
    assert len(mirror.bad) == 1 and mirror.bad[0].offset == 0


def test_read_file(tmp_path):
    path = tmp_path / "uart1.bin"
    path.write_bytes(b"".join(wire(block) for block, _, _ in GOLDEN))
    assert len(canmirror.read_file(path).frames) == len(GOLDEN)
