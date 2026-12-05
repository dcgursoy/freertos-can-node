# SPDX-License-Identifier: MIT
"""fcn_tools.canmirror, the reader of the CAN mirror of the Cortex-M3 build (UART1), without
QEMU: COBS both ways, against packets the node's own encoder (then in platform/cm3/cm3_can.c,
now in cm3_link.c) wrote in a QEMU run of node A, and every block the reader must refuse rather
than turn into a frame. The link's other packets (platform/cm3/cm3_link.h): each type both ways,
its fixed length, the order of the checks, the node's control packets in the mirror, and the
stream decoder fed in pieces. The link's vectors, shared with the C codec, are in
test_canlink_vectors.py. The mirror of a running node is decoded in
tests/target/test_node_cm3.py."""
from __future__ import annotations

import can
import pytest

from fcn_tools import canmirror, e2e, udpbus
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


# ------------------------------------------------------------------ the link's other types


def raw(packet_type: int, payload: bytes, crc: bool = True) -> bytes:
    """Any type byte and payload on the wire, of any length, with a valid CRC unless `crc` is
    false: what encode_packet() refuses to make."""
    packet = bytes([packet_type]) + payload
    packet += bytes([canmirror.crc8(packet) ^ (0 if crc else 0x01)])
    return canmirror.cobs_encode(packet) + b"\x00"


def sim_done(**fields) -> canmirror.SimDone:
    counters = {name: 1000 * i + 7 for i, name in enumerate(canmirror.SIM_DONE_COUNTERS)}
    values = {"id": 9, "op": canmirror.SIM_FAULT, "ok": 1, "state": 2, "fault": 3, "tec": 248,
              "rec": 0x1234, "counters": counters}
    return canmirror.SimDone(**(values | fields))


def frame_values(value):
    """A value made comparable: a can.Message as its fields, anything else as itself."""
    if isinstance(value, can.Message):
        return (value.arbitration_id, value.is_extended_id, value.is_remote_frame, value.dlc,
                bytes(value.data))
    return value


ROUND_TRIPS = [
    (canmirror.FRAME_OUT, message(0x123, b"\x11\x22\x33")),
    (canmirror.FRAME_IN, message(0x7E0, b"\x03\x22\xfd\x00\x00\x00\x00\x00")),
    (canmirror.FRAME_IN, can.Message(arbitration_id=0x18DAF110, is_extended_id=True, dlc=0,
                                     data=b"")),
    (canmirror.ONLINE, canmirror.Online(0x12345678)),
    (canmirror.ONLINE, canmirror.Online(0, 7)),
    (canmirror.SYNC, canmirror.Sync(0xDEADBEEF)),
    (canmirror.SIM, canmirror.Sim(1, canmirror.SIM_INJECT_TX, 32)),
    (canmirror.SIM, canmirror.Sim(255, canmirror.SIM_STATUS)),
    (canmirror.SIM_DONE, sim_done()),
    (canmirror.SIM_DONE, sim_done(ok=0, counters={
        name: 0xFFFFFFFF for name in canmirror.SIM_DONE_COUNTERS})),
]


@pytest.mark.parametrize("packet_type, value", ROUND_TRIPS)
def test_every_type_round_trips(packet_type, value):
    wire_bytes = canmirror.encode(packet_type, value)
    assert len(wire_bytes) == canmirror.PAYLOAD_LEN[packet_type] + canmirror.OVERHEAD
    assert b"\x00" not in wire_bytes[:-1] and wire_bytes[-1] == 0
    packet = canmirror.decode_block(wire_bytes[:-1])
    assert packet.type == packet_type
    assert frame_values(packet.value) == frame_values(value)


def test_the_named_encoders_write_what_encode_writes():
    frame = message(0x7E8, b"\x10\x14\x62\xfd\x00\x01\x02\x03")
    assert canmirror.encode_frame(frame) == canmirror.encode(canmirror.FRAME_OUT, frame)
    assert canmirror.encode_frame_in(frame) == canmirror.encode(canmirror.FRAME_IN, frame)
    assert canmirror.encode_online(5) == canmirror.encode(
        canmirror.ONLINE, canmirror.Online(5, canmirror.LINK_VERSION))
    assert canmirror.encode_sync(5) == canmirror.encode(canmirror.SYNC, canmirror.Sync(5))
    assert canmirror.encode_sim(3, canmirror.SIM_INJECT_RX, 2) == canmirror.encode(
        canmirror.SIM, canmirror.Sim(3, canmirror.SIM_INJECT_RX, 2))
    # A FRAME_OUT and a FRAME_IN of one frame differ in the type byte (and so in the CRC) only.
    out_packet = canmirror.cobs_decode(canmirror.encode_frame(frame)[:-1])
    in_packet = canmirror.cobs_decode(canmirror.encode_frame_in(frame)[:-1])
    assert out_packet[1:-1] == in_packet[1:-1] and (out_packet[0], in_packet[0]) == (0x01, 0x11)


@pytest.mark.parametrize("packet_type, value", [
    (canmirror.ONLINE, canmirror.Online(1 << 32)),
    (canmirror.SYNC, canmirror.Sync(-1)),
    (canmirror.SIM, canmirror.Sim(256, 0)),
    (canmirror.SIM_DONE, sim_done(tec=1 << 16)),
    (canmirror.SIM_DONE, sim_done(counters={"tx_frames": 1})),
    (canmirror.SYNC, canmirror.Online(1)),           # another type's value
    (canmirror.FRAME_IN, canmirror.Sync(1)),
    (0x04, canmirror.Sync(1)),                        # no type
    (canmirror.FRAME_OUT, message(0x800, b"")),       # no valid frame (udpbus.encode)
])
def test_a_value_that_does_not_fit_its_packet_is_refused(packet_type, value):
    with pytest.raises(ValueError):
        canmirror.encode(packet_type, value)


# ------------------------------------------------------------------- the fixed lengths


@pytest.mark.parametrize("packet_type", sorted(canmirror.ALL_TYPES))
def test_the_encoder_makes_each_type_at_its_length_only(packet_type):
    length = canmirror.PAYLOAD_LEN[packet_type]
    assert len(canmirror.encode_packet(packet_type, bytes(length))) == length + 4
    for wrong in (length - 1, length + 1, 0):
        with pytest.raises(ValueError, match="carries"):
            canmirror.encode_packet(packet_type, bytes(wrong))


@pytest.mark.parametrize("packet_type", [0x00, 0x04, 0x10, 0x14, 0x21, 0xFF])
def test_the_encoder_refuses_a_byte_that_is_no_type(packet_type):
    with pytest.raises(ValueError, match="none of the link's"):
        canmirror.encode_packet(packet_type, bytes(16))


@pytest.mark.parametrize("packet_type", sorted(canmirror.ALL_TYPES))
@pytest.mark.parametrize("delta", [-1, +1])
def test_a_packet_one_byte_off_its_length_is_bad_though_its_crc_holds(packet_type, delta):
    length = canmirror.PAYLOAD_LEN[packet_type] + delta
    decoder = canmirror.StreamDecoder()
    [bad] = decoder.feed(raw(packet_type, bytes(range(1, length + 1))))
    # The longest type with one byte more is longer than any packet, as in cm3_link.c.
    longest = length > canmirror.PAYLOAD_MAX
    assert isinstance(bad, canmirror.BadPacket)
    assert bad.kind == ("overlong" if longest else "length"), bad
    assert (decoder.packets, decoder.bad) == (0, 1)


def test_a_frame_out_of_21_bytes_is_bad_never_a_frame():
    # The FRAME_OUT of a valid frame with one byte too many in the layout, its CRC made for
    # all of them: 21 bytes on the wire where a FRAME_OUT has 20.
    layout = udpbus.encode(message(0x123, b"\x11\x22\x33")) + b"\x00"
    too_long = raw(canmirror.FRAME_OUT, layout)
    assert len(too_long) == canmirror.WIRE_LEN + 1
    mirror = canmirror.read(wire(GOLDEN[0][0]) + too_long + wire(GOLDEN[1][0]))
    assert [m.arbitration_id for m in mirror.frames] == [0x020, 0x030]
    assert [(b.offset, b.kind) for b in mirror.bad] == [(canmirror.WIRE_LEN, "length")]
    assert "carries 16 bytes, not 17" in mirror.bad[0].reason


# ---------------------------------------------------------------- the order of the checks


ONLINE_WIRE = canmirror.encode_online(0x01020304)


@pytest.mark.parametrize("block, kind", [
    (b"\x01" * (canmirror.BLOCK_MAX + 1), "overlong"),        # 61 zero bytes, one too many
    (b"\xff" + b"\x11" * 70, "overlong"),                     # cut too, but overlong first
    (b"\x05\x11\x22", "cobs"),                                # a run cut short
    (b"\x01", "length"),                                      # nothing: no type, no CRC
    (b"\x02\x02", "length"),                                  # a type, no CRC
    (raw(0x02, bytes(4), crc=False)[:-1], "crc"),             # wrong length and CRC: CRC first
    (raw(0x04, bytes(16), crc=False)[:-1], "crc"),            # no type and a bad CRC: CRC first
    (ONLINE_WIRE[:3] + bytes([ONLINE_WIRE[3] ^ 0x40]) + ONLINE_WIRE[4:-1], "crc"),
    (raw(0x04, bytes(16))[:-1], "type"),                      # CRC holds, no such type
    (raw(0x14, bytes(3))[:-1], "type"),                       # no type: before the length
    (raw(canmirror.FRAME_IN, bytes(17))[:-1], "length"),     # the length before the direction
    (canmirror.encode_frame_in(message(0x7E0, b"\x02\x10\x02"))[:-1], "direction"),
    (raw(canmirror.FRAME_OUT, bytes([0x23, 1, 0, 0, 9]) + bytes(11))[:-1], "payload"),  # DLC 9
])
def test_a_bad_block_is_classified_in_cm3_link_c_s_order(block, kind):
    # The order of cm3_link.c's finish(): overlong, COBS, CRC (when there are two bytes), type,
    # length; then what a reader of the node's packets refuses.
    decoder = canmirror.StreamDecoder(canmirror.NODE_TO_HOST)
    [bad] = decoder.feed(block + b"\x00" + ONLINE_WIRE)[:1]
    assert isinstance(bad, canmirror.BadPacket) and bad.kind == kind, bad
    assert bad.offset == 0
    with pytest.raises(canmirror.LinkError) as error:
        canmirror.decode_block(block, canmirror.NODE_TO_HOST)
    assert error.value.kind == kind
    # The next packet is whole.
    assert decoder.packets == 1 and decoder.bad == 1


def test_the_longest_packet_is_no_overlong_block():
    longest = canmirror.encode(canmirror.SIM_DONE, sim_done())
    assert len(longest) == canmirror.WIRE_MAX and len(longest) - 1 == canmirror.BLOCK_MAX
    assert canmirror.decode_block(longest[:-1]).type == canmirror.SIM_DONE


# ---------------------------------------------------------- control packets in the mirror


def test_online_and_sim_done_are_control_neither_frames_nor_bad():
    done = sim_done()
    data = (b"\x00" + ONLINE_WIRE + wire(GOLDEN[0][0])
            + canmirror.encode(canmirror.SIM_DONE, done) + wire(GOLDEN[1][0]))
    mirror = canmirror.read(data)
    assert mirror.bad == [] and mirror.tail_bytes == 0 and mirror.empty == 1
    assert [m.arbitration_id for m in mirror.frames] == [0x020, 0x030]
    # The frames are numbered among themselves: control packets take no position.
    assert [m.timestamp for m in mirror.frames] == [0.0, 1.0]
    assert [(p.type, p.offset, p.value) for p in mirror.control] == [
        (canmirror.ONLINE, 1, canmirror.Online(0x01020304, canmirror.LINK_VERSION)),
        (canmirror.SIM_DONE, 1 + len(ONLINE_WIRE) + canmirror.WIRE_LEN, done)]


@pytest.mark.parametrize("host_packet", [
    canmirror.encode_frame_in(message(0x7E0, b"\x02\x10\x02")),
    canmirror.encode_sync(0x01020304),
    canmirror.encode_sim(1, canmirror.SIM_STATUS),
])
def test_a_packet_of_the_host_s_direction_in_the_mirror_is_bad(host_packet):
    good = wire(GOLDEN[0][0])
    mirror = canmirror.read(good + host_packet + good)
    assert len(mirror.frames) == 2 and mirror.control == []
    assert [(b.offset, b.kind) for b in mirror.bad] == [(len(good), "direction")]


def test_a_lone_delimiter_is_an_empty_block_not_bad():
    # Already so before the link's other types (read() skipped an empty block). A sender that
    # may have cut a packet off writes one first, so that its next packet is whole.
    for data in (b"\x00", b"\x00\x00\x00", wire(GOLDEN[0][0]) + b"\x00" + wire(GOLDEN[1][0])):
        mirror = canmirror.read(data)
        assert mirror.bad == [] and mirror.tail_bytes == 0
        assert mirror.empty == data.count(0) - len(mirror.frames)


@pytest.mark.parametrize("cut", range(canmirror.WIRE_LEN))
def test_a_leading_delimiter_keeps_the_online_after_a_cut_packet_whole(cut):
    # A reset cuts a FRAME_OUT after `cut` bytes; the next start writes 0x00, then ONLINE.
    frame_out = wire(GOLDEN[2][0])
    data = wire(GOLDEN[0][0]) + frame_out[:cut] + b"\x00" + ONLINE_WIRE
    mirror = canmirror.read(data)
    assert [p.value for p in mirror.control] == [canmirror.Online(0x01020304)]
    # The cut packet is one bad block, none if nothing of it was written, and a frame if all
    # but its own delimiter was (the leading 0x00 ends it).
    if cut == 0:
        assert (len(mirror.frames), mirror.bad, mirror.empty) == (1, [], 1)
    elif cut == canmirror.WIRE_LEN - 1:
        assert (len(mirror.frames), mirror.bad) == (2, [])
    else:
        assert len(mirror.frames) == 1
        assert [b.offset for b in mirror.bad] == [canmirror.WIRE_LEN]


# --------------------------------------------------------------------- the stream decoder


def a_stream() -> bytes:
    return (b"\x00" + ONLINE_WIRE + b"".join(wire(block) for block, _, _ in GOLDEN)
            + wire(GOLDEN[0][0])[:7] + b"\x00"                       # a cut packet: bad
            + canmirror.encode(canmirror.SIM_DONE, sim_done()) + b"\x00"
            + wire(GOLDEN[4][0])[:5])                                 # the tail


@pytest.mark.parametrize("piece", [1, 2, 5, 19, 20, 21, 62, 1 << 16])
def test_the_stream_decoder_in_pieces_gives_what_read_gives(piece):
    data = a_stream()
    decoder = canmirror.StreamDecoder(canmirror.NODE_TO_HOST)
    items = []
    for start in range(0, len(data), piece):
        items += decoder.feed(data[start:start + piece])
    mirror = canmirror.read(data)
    packets = [item for item in items if isinstance(item, canmirror.Packet)]
    assert [frame_values(p.value) for p in packets if p.type == canmirror.FRAME_OUT] == [
        frame_values(m) for m in mirror.frames]
    assert [p for p in packets if p.type != canmirror.FRAME_OUT] == mirror.control
    assert [item for item in items if isinstance(item, canmirror.BadPacket)] == mirror.bad
    assert decoder.pending == mirror.tail_bytes == 5
    assert (decoder.packets, decoder.bad, decoder.empty) == (7, 1, 2)
    assert decoder.offset == len(data)
    # Offsets are the blocks' starts in the stream.
    assert data[packets[0].offset - 1] == 0 and packets[0].offset == 1


def test_an_overlong_block_is_one_bad_block_and_the_next_packet_is_whole():
    decoder = canmirror.StreamDecoder()
    junk = bytes(range(1, 256)) * 40
    items = []
    for start in range(0, len(junk), 1000):
        items += decoder.feed(junk[start:start + 1000])
    assert items == [] and decoder.pending == len(junk)
    items = decoder.feed(b"\x00" + ONLINE_WIRE)
    assert [type(item) for item in items] == [canmirror.BadPacket, canmirror.Packet]
    assert (items[0].offset, items[0].kind) == (0, "overlong")
    assert str(len(junk)) in items[0].reason
    assert items[1].offset == len(junk) + 1 and items[1].value == canmirror.Online(0x01020304)
