# SPDX-License-Identifier: MIT
"""The vectors of UART1's link in tests/cm3/test_cm3_link.c, held against fcn_tools.canmirror.

tests/cm3/test_cm3_link.c holds the one table of the link's wire bytes, between the BEGIN and
END marker lines, and runs the node's codec (platform/cm3/cm3_link.c) against it in QEMU. The
tests below read the same table and run the host's codec against it: each vector's payload
encodes to its wire bytes, and the wire bytes decode, whole or fed in pieces, to a packet of its
type that gives the payload back. The bytes alone would let both of Python's directions agree on
a wrong layout (a field's byte order, the order of the fields), so each vector also has the
value it means, written here from the C side (test_cm3_link.c's frames, cm3_link.h's fields):
the payload must read as that value, and the value and the named encoders the host sends with
must write the vector's wire bytes. So the two codecs, one in C and one in Python, are held to
the same bytes and to the same meaning of them, and a change to either side (a CRC's init, a
type, a length, the COBS, a field) that is not made to the other fails the side that drifted.
The constants of cm3_link.h are read too and compared with canmirror's.
"""
from __future__ import annotations

import re
from pathlib import Path

import can
import pytest

from fcn_tools import canmirror

ROOT = Path(__file__).resolve().parents[2]
C_TEST = ROOT / "tests" / "cm3" / "test_cm3_link.c"
C_HEADER = ROOT / "platform" / "cm3" / "cm3_link.h"
BEGIN = "/* BEGIN LINK VECTORS (tests/python/test_canlink_vectors.py) */"
END = "/* END LINK VECTORS */"

# One entry, {"<name>", 0x<type>U, "<payload>", "<wire>"}, with the payload and the wire each
# one string literal or several adjacent ones (C joins them), and any white space between the
# tokens, as clang-format lays them out.
_LITERALS = r'((?:"[0-9a-f]*"\s*)+)'
_ENTRY = re.compile(r'\{\s*"(\w+)"\s*,\s*0x([0-9A-Fa-f]{2})U\s*,\s*' + _LITERALS + r",\s*"
                    + _LITERALS + r"\}\s*,")


def joined(literals: str) -> bytes:
    return bytes.fromhex("".join(re.findall(r'"([0-9a-f]*)"', literals)))


def read_vectors() -> list[tuple[str, int, bytes, bytes]]:
    """The table's entries, (name, type, payload, wire). Every character between the markers
    must belong to an entry, so that an entry this parser cannot read fails here rather than
    being skipped."""
    text = C_TEST.read_text(encoding="utf-8")
    body = text[text.index(BEGIN) + len(BEGIN):text.index(END)]
    vectors = [(m[1], int(m[2], 16), joined(m[3]), joined(m[4])) for m in _ENTRY.finditer(body)]
    rest = _ENTRY.sub("", body)
    assert rest.strip() == "", f"text between the markers that is no entry: {rest.strip()!r}"
    return vectors


VECTORS = read_vectors()


def frame(arbitration_id: int, data: bytes = b"", *, dlc: int | None = None,
          extended: bool = False, remote: bool = False) -> can.Message:
    return can.Message(arbitration_id=arbitration_id, is_extended_id=extended,
                       is_remote_frame=remote, dlc=len(data) if dlc is None else dlc, data=data)


def counters(value: int | None = None) -> dict[str, int]:
    """SIM_DONE's counters, each `value`, or 1, 2, ... 12 in their order without one."""
    return {name: i + 1 if value is None else value
            for i, name in enumerate(canmirror.SIM_DONE_COUNTERS)}


# What each vector means, by name: the frames are test_cm3_link.c's s_frames, the others the
# fields cm3_link.h gives the payload. A vector without an entry here fails, so a new one cannot
# skip the check.
MEANINGS = {
    "frame_out_base": frame(0x123, b"\x11\x22\x33"),
    "frame_out_extended": frame(0x18DAF110, bytes(range(1, 9)), extended=True),
    "frame_out_remote": frame(0x7FF, dlc=2, remote=True),
    "frame_out_empty": frame(0x000),
    "frame_in_uds": frame(0x7E0, b"\x03\x22\xfd" + bytes(5)),
    "frame_in_crc_zero": frame(0x7E0, b"\x03\x22\xf1\x10" + bytes(4)),
    "frame_out_crc_zero": frame(0x7E8, b"\x02\x10\x35"),
    "online": canmirror.Online(0x12345678, 1),
    "online_zero_nonce": canmirror.Online(0, 1),
    "sim_done": canmirror.SimDone(7, canmirror.SIM_FAULT, ok=1, state=1, fault=3, tec=128, rec=0,
                                  counters=counters()),
    "sim_done_no_zero": canmirror.SimDone(0xFF, 0xFF, ok=0xFF, state=0xFF, fault=0xFF,
                                          tec=0xFFFF, rec=0xFFFF, counters=counters(0xFFFFFFFF),
                                          pad=0xFF),
    "sync": canmirror.Sync(0xDEADBEEF),
    "sync_zero_nonce": canmirror.Sync(0),
    "sim_inject_tx": canmirror.Sim(2, canmirror.SIM_INJECT_TX, 32),
}

# The encoder of each type that the host and its tests call by name, given the value.
NAMED_ENCODERS = {
    canmirror.FRAME_OUT: canmirror.encode_frame,
    canmirror.FRAME_IN: canmirror.encode_frame_in,
    canmirror.ONLINE: lambda value: canmirror.encode_online(value.nonce, value.version),
    canmirror.SYNC: lambda value: canmirror.encode_sync(value.nonce),
    canmirror.SIM: lambda value: canmirror.encode_sim(value.id, value.op, value.arg),
}


def comparable(value):
    """A value made comparable: a can.Message (which has no ==) as its fields, else itself."""
    if isinstance(value, can.Message):
        return (value.arbitration_id, value.is_extended_id, value.is_remote_frame, value.dlc,
                bytes(value.data))
    return value


def test_the_table_has_vectors_of_every_type_with_unique_names():
    names = [name for name, _, _, _ in VECTORS]
    assert len(names) == len(set(names)) and len(names) >= 6
    assert {packet_type for _, packet_type, _, _ in VECTORS} == canmirror.ALL_TYPES


def test_the_table_has_a_frame_in_and_a_frame_out_whose_crc_is_zero():
    # COBS's trailing-zero case: a CRC of 0x00, the packet's last byte, ends the block with an
    # empty last run, the code byte 0x01, before the delimiter. A codec that drops that last zero
    # or leaves out its code byte passes every vector without one, so the table keeps one of each
    # frame type.
    zero_crc = {packet_type for _, packet_type, payload, wire in VECTORS
                if canmirror.crc8(bytes([packet_type]) + payload) == 0 and wire[-2:] == b"\x01\x00"}
    assert {canmirror.FRAME_IN, canmirror.FRAME_OUT} <= zero_crc


def test_the_constants_are_cm3_link_h_s():
    defines = {m[1]: int(m[2], 0) for m in re.finditer(
        r"^#define CM3_LINK_(\w+)\s+(0x[0-9A-Fa-f]+|\d+)U\b", C_HEADER.read_text(encoding="utf-8"),
        re.MULTILINE)}
    assert {name: defines[name] for name in canmirror.TYPE_NAMES.values()} == {
        name: packet_type for packet_type, name in canmirror.TYPE_NAMES.items()}
    assert defines["LAYOUT_BYTES"] == canmirror.PAYLOAD_LEN[canmirror.FRAME_OUT]
    assert defines["LAYOUT_BYTES"] == canmirror.PAYLOAD_LEN[canmirror.FRAME_IN]
    for name in ("ONLINE", "SIM_DONE", "SYNC", "SIM"):
        assert defines[f"{name}_BYTES"] == canmirror.PAYLOAD_LEN[getattr(canmirror, name)], name
    assert defines["SIM_DONE_COUNTS"] == len(canmirror.SIM_DONE_COUNTERS)
    assert defines["VERSION"] == canmirror.LINK_VERSION
    assert defines["OVERHEAD"] == canmirror.OVERHEAD


@pytest.mark.parametrize("name, packet_type, payload, wire", VECTORS,
                         ids=[vector[0] for vector in VECTORS])
def test_the_payload_encodes_to_the_wire_bytes(name, packet_type, payload, wire):
    assert len(payload) == canmirror.PAYLOAD_LEN[packet_type]
    assert len(wire) == len(payload) + canmirror.OVERHEAD
    assert canmirror.encode_packet(packet_type, payload) == wire
    # Through the value the payload carries, too.
    value = canmirror.value_of(packet_type, payload)
    assert canmirror.encode(packet_type, value) == wire


@pytest.mark.parametrize("name, packet_type, payload, wire", VECTORS,
                         ids=[vector[0] for vector in VECTORS])
def test_the_wire_bytes_decode_to_the_payload(name, packet_type, payload, wire):
    decoder = canmirror.StreamDecoder()
    [packet] = decoder.feed(wire)
    assert isinstance(packet, canmirror.Packet), packet
    assert (packet.type, packet.offset) == (packet_type, 0)
    assert canmirror.payload_of(packet_type, packet.value) == payload
    assert (decoder.packets, decoder.bad, decoder.empty, decoder.pending) == (1, 0, 0, 0)


def test_every_vector_has_its_meaning():
    assert {name for name, _, _, _ in VECTORS} == set(MEANINGS)


@pytest.mark.parametrize("name, packet_type, payload, wire", VECTORS,
                         ids=[vector[0] for vector in VECTORS])
def test_the_payload_means_what_the_c_side_put_in_it(name, packet_type, payload, wire):
    meaning = MEANINGS[name]
    assert comparable(canmirror.value_of(packet_type, payload)) == comparable(meaning)
    assert canmirror.encode(packet_type, meaning) == wire
    if packet_type in NAMED_ENCODERS:
        assert NAMED_ENCODERS[packet_type](meaning) == wire


def test_the_named_encoders_write_the_vectors_from_literal_arguments():
    # The packets a host sends the node, spelled as a caller writes them.
    wire = {name: vector_wire for name, _, _, vector_wire in VECTORS}
    assert canmirror.encode_online(0x12345678) == wire["online"]
    assert canmirror.encode_sync(0xDEADBEEF) == wire["sync"]
    assert canmirror.encode_sim(2, canmirror.SIM_INJECT_TX, 32) == wire["sim_inject_tx"]
    assert canmirror.encode_frame_in(frame(0x7E0, b"\x03\x22\xfd" + bytes(5))) == wire[
        "frame_in_uds"]


def test_the_frame_out_vectors_read_back_as_their_frames():
    names = [name for name, packet_type, _, _ in VECTORS if packet_type == canmirror.FRAME_OUT]
    assert names
    mirror = canmirror.read(b"".join(wire for name, _, _, wire in VECTORS if name in names))
    assert mirror.bad == [] and mirror.control == [] and mirror.tail_bytes == 0
    assert [comparable(m) for m in mirror.frames] == [comparable(MEANINGS[n]) for n in names]


@pytest.mark.parametrize("piece", [1, 2, 3, 7, 19, 61, 62, 1000])
def test_the_table_as_one_stream_decodes_in_pieces_of_any_size(piece):
    stream = b"".join(wire for _, _, _, wire in VECTORS)
    decoder = canmirror.StreamDecoder()
    packets = []
    for start in range(0, len(stream), piece):
        packets += decoder.feed(stream[start:start + piece])
    offsets = [sum(len(wire) for _, _, _, wire in VECTORS[:i]) for i in range(len(VECTORS))]
    assert [(p.type, p.offset, canmirror.payload_of(p.type, p.value)) for p in packets] == [
        (packet_type, offset, payload)
        for (_, packet_type, payload, _), offset in zip(VECTORS, offsets, strict=True)]
    assert decoder.offset == len(stream) and decoder.bad == 0
