# SPDX-License-Identifier: MIT
"""The packets of UART1, the Cortex-M3 node's link to the host, and the CAN mirror they carry.

QEMU's mps2-an385 has no CAN controller, so the node on the M3 runs over a stand-in
(platform/cm3/cm3_can.c) that completes every frame and writes each one it completed with
TX_DONE to UART1 as a FRAME_OUT packet (made by platform/cm3/cm3_link.c's encoder). The target
harness puts what UART1 sends into a file (fcn_tools.qemu: uart1.bin), and read() turns that
file back into frames, as python-can's can.Message, which the DBC decoder and its E2E check
take as they take a frame from the bus:

    from fcn_tools import canmirror
    from fcn_tools.decode import Decoder
    mirror = canmirror.read_file("run1/uart1.bin")
    decoder = Decoder()
    frames = [decoder.decode(message) for message in mirror.frames]

The module also makes and reads the link's other packets (platform/cm3/cm3_link.h), for a
reader of a live stream: StreamDecoder takes the bytes as they come, and the encoders write
any of the six types.

THE PACKETS (platform/cm3/cm3_link.h). A packet is a type byte, the type's payload, and a
CRC-8/SAE-J1850 (init 0xFF, final XOR 0xFF) of the type and the payload. Each type has one
payload length; a packet of any other length is bad. The types of the two directions differ, so
a packet echoed back to its sender is bad there too.

    type                 dir          payload, little-endian                  bytes  wire
    0x01 FRAME_OUT       node->host   a frame, the UDP bus's 16-byte layout      16    20
    0x02 ONLINE          node->host   nonce u32, link version u8                  5     9
    0x03 SIM_DONE        node->host   id u8, op u8, ok u8, state u8, fault u8,   58    62
                                      pad u8, tec u16, rec u16, 12 x u32
    0x11 FRAME_IN        host->node   a frame, the UDP bus's 16-byte layout      16    20
    0x12 SYNC            host->node   nonce u32                                   4     8
    0x13 SIM             host->node   id u8, op u8, arg u32                       6    10

The 16-byte layout is the UDP bus's (platform/posix/can_backend.h), which fcn_tools.udpbus
encodes and decodes, with its checks. A FRAME_OUT is, byte for byte, the 18-byte packet of the
Phase-7 mirror (PACKET_LEN, WIRE_LEN).

ON THE WIRE a packet is COBS-encoded, which leaves no zero byte in it, and followed by one zero
byte, the delimiter: OVERHEAD bytes more than its payload. The file holds the packets of one
QEMU process, every reset of the board included. A packet cut off by a reset, or the guest's
UART1 written mid-packet by anything else, ends in a block that does not decode or whose CRC
does not hold: it is counted as bad, with its offset and why, never turned into a frame. A lone
delimiter is an empty block, counted as such and not bad: a sender that may have cut a packet
off writes one first, so that its next packet is whole. Bytes after the last delimiter are a
packet the power-off (the harness's kill) cut short: counted as the tail, not as bad. In the
mirror, a node's ONLINE and SIM_DONE are control packets, neither frames nor bad; a packet of
the host's direction there is bad.

There is no time on the wire: a message's timestamp is its position in the stream (0.0, 1.0,
...), which keeps the order and says nothing about when it was sent. QEMU's times are never
figures anyway (fcn_tools.qemu).
"""
from __future__ import annotations

import struct
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path

import can

from . import e2e, udpbus

#: The packet types, byte 0 of a packet (CM3_LINK_* in cm3_link.h).
FRAME_OUT = 0x01
ONLINE = 0x02
SIM_DONE = 0x03
FRAME_IN = 0x11
SYNC = 0x12
SIM = 0x13
TYPE_NAMES = {FRAME_OUT: "FRAME_OUT", ONLINE: "ONLINE", SIM_DONE: "SIM_DONE",
              FRAME_IN: "FRAME_IN", SYNC: "SYNC", SIM: "SIM"}
#: The types each side sends: a reader of one direction takes only these.
NODE_TO_HOST = frozenset({FRAME_OUT, ONLINE, SIM_DONE})
HOST_TO_NODE = frozenset({FRAME_IN, SYNC, SIM})
ALL_TYPES = NODE_TO_HOST | HOST_TO_NODE

#: The frame inside a FRAME_OUT or FRAME_IN: the UDP bus's layout.
FRAME_LEN = udpbus.DATAGRAM_LEN
#: The payload of each type, in bytes (CM3_LINK_*_BYTES).
PAYLOAD_LEN = {FRAME_OUT: FRAME_LEN, ONLINE: 5, SIM_DONE: 58, FRAME_IN: FRAME_LEN, SYNC: 4,
               SIM: 6}
#: Bytes on the wire beyond the payload: type, CRC, COBS's code byte, the delimiter
#: (CM3_LINK_OVERHEAD). No packet holds a run of 254 non-zero bytes, which would cost one more.
OVERHEAD = 4
#: The largest payload, packet (type, payload, CRC) and wire form (with the delimiter).
PAYLOAD_MAX = max(PAYLOAD_LEN.values())
PACKET_MAX = PAYLOAD_MAX + 2
WIRE_MAX = PAYLOAD_MAX + OVERHEAD
#: The longest block (the bytes between two delimiters) that can hold a packet. A longer one is
#: bad whatever it holds, and a reader keeps no more of it than this.
BLOCK_MAX = WIRE_MAX - 1

#: The link version an ONLINE carries (CM3_LINK_VERSION).
LINK_VERSION = 1

#: The operations of a SIM packet: report the controller's state, set a bus fault (arg: the
#: fault), make the next `arg` transmissions or receptions fail.
SIM_STATUS = 0
SIM_FAULT = 1
SIM_INJECT_TX = 2
SIM_INJECT_RX = 3
#: The counters at the end of a SIM_DONE, in their order: the controller model's statistics
#: (can_ctrl_stats_t), then the driver's own.
SIM_DONE_COUNTERS = (
    "tx_frames", "tx_attempts_failed", "tx_aborted",
    "rx_frames", "rx_errors", "rx_lost_fault",
    "wire_overruns", "bus_off_events", "late_resyncs",
    "rx_fifo_overruns", "link_bad", "rx_before_sync",
)

#: Byte 0 of a mirror packet, a frame the node transmitted (CM3_CAN_MIRROR_TX): FRAME_OUT.
PACKET_TX = FRAME_OUT
#: Bytes of a FRAME_OUT packet before encoding (CM3_CAN_MIRROR_PACKET) and on the wire with
#: COBS's code byte and the delimiter (CM3_CAN_MIRROR_WIRE).
PACKET_LEN = 18
WIRE_LEN = 20
DELIMITER = 0x00

_U32 = struct.Struct("<I")
_ONLINE = struct.Struct("<IB")
_SIM = struct.Struct("<BBI")
_SIM_DONE = struct.Struct(f"<6B2H{len(SIM_DONE_COUNTERS)}I")

assert PACKET_LEN == 1 + PAYLOAD_LEN[FRAME_OUT] + 1
assert WIRE_LEN == PAYLOAD_LEN[FRAME_OUT] + OVERHEAD
assert (_ONLINE.size, _U32.size, _SIM.size, _SIM_DONE.size) == (
    PAYLOAD_LEN[ONLINE], PAYLOAD_LEN[SYNC], PAYLOAD_LEN[SIM], PAYLOAD_LEN[SIM_DONE])
assert PACKET_MAX < 254


def crc8(data: bytes) -> int:
    """CRC-8/SAE-J1850 of `data` as lib/crc computes the link's (init 0xFF, final XOR 0xFF):
    AUTOSAR's Crc_CalculateCRC8, which fcn_tools.e2e has."""
    return e2e.crc_calculate_crc8(data, 0, True)


# ----------------------------------------------------------------------------------- COBS


def cobs_encode(data: bytes) -> bytes:
    """`data` in COBS (Cheshire and Baker, 1999), without the delimiter: each run of non-zero
    bytes after a code byte that is its length plus one, a code byte 0xFF for a run of 254 that
    no zero byte ends. The encoder of cm3_link.c for the packets it makes (at most PACKET_MAX
    bytes, so never a run of 254)."""
    out = bytearray([0])
    code_at = 0
    code = 1
    for byte in data:
        if byte == 0:
            out[code_at] = code
            code_at = len(out)
            out.append(0)
            code = 1
        else:
            out.append(byte)
            code += 1
            if code == 0xFF:
                out[code_at] = code
                code_at = len(out)
                out.append(0)
                code = 1
    out[code_at] = code
    return bytes(out)


def cobs_decode(block: bytes) -> bytes:
    """The bytes a COBS `block` (between two delimiters, without them) encodes. ValueError if it
    is none: empty, a zero byte in it, or a code byte whose run goes past its end."""
    if not block:
        raise ValueError("an empty block")
    out = bytearray()
    i = 0
    while i < len(block):
        code = block[i]
        if code == 0:
            raise ValueError(f"a zero byte at {i} inside the block")
        end = i + code
        if end > len(block):
            raise ValueError(f"code byte {code} at {i} runs past the block's {len(block)} bytes")
        out += block[i + 1:end]
        i = end
        # A run shorter than 254 was ended by a zero byte, unless it is the last one.
        if code != 0xFF and i < len(block):
            out.append(0)
    return bytes(out)


# ------------------------------------------------------------------------ the payloads


@dataclass(frozen=True)
class Online:
    """ONLINE: the node's controller started. `nonce` names the start; SYNC answers with it."""
    nonce: int
    version: int = LINK_VERSION


@dataclass(frozen=True)
class Sync:
    """SYNC: everything the host writes after it is live, for the start whose ONLINE carried
    `nonce`."""
    nonce: int


@dataclass(frozen=True)
class Sim:
    """SIM: simulation control of the bus and the controller (one of SIM_*, with its arg). `id`
    is the host's, and comes back in the SIM_DONE."""
    id: int
    op: int
    arg: int = 0


@dataclass
class SimDone:
    """SIM_DONE: the SIM with `id` and `op` applied (`ok` 1) or refused (0), and the controller
    after it: its error state and bus fault as the C enumerations number them, its error
    counters, and SIM_DONE_COUNTERS by name. `pad`, the byte after `fault`, is kept as read, so
    that every payload reads back to itself; the node writes it zero."""
    id: int
    op: int
    ok: int
    state: int
    fault: int
    tec: int
    rec: int
    counters: dict[str, int] = field(default_factory=lambda: dict.fromkeys(SIM_DONE_COUNTERS, 0))
    pad: int = 0


#: What a packet's payload is read into: a frame (FRAME_OUT, FRAME_IN) or one of the above.
Value = can.Message | Online | Sync | Sim | SimDone


def payload_of(packet_type: int, value: Value) -> bytes:
    """The payload of a packet of `packet_type` that carries `value`. ValueError for a type
    that is none of the six, a value of another type's kind, or a field out of its range; a
    frame's errors are fcn_tools.udpbus.encode's."""
    try:
        if packet_type in (FRAME_OUT, FRAME_IN) and isinstance(value, can.Message):
            return udpbus.encode(value)
        if packet_type == ONLINE and isinstance(value, Online):
            return _ONLINE.pack(value.nonce, value.version)
        if packet_type == SYNC and isinstance(value, Sync):
            return _U32.pack(value.nonce)
        if packet_type == SIM and isinstance(value, Sim):
            return _SIM.pack(value.id, value.op, value.arg)
        if packet_type == SIM_DONE and isinstance(value, SimDone):
            if set(value.counters) != set(SIM_DONE_COUNTERS):
                raise ValueError(f"SIM_DONE's counters are {SIM_DONE_COUNTERS}")
            return _SIM_DONE.pack(value.id, value.op, value.ok, value.state, value.fault, value.pad,
                                  value.tec, value.rec,
                                  *(value.counters[name] for name in SIM_DONE_COUNTERS))
    except struct.error as error:
        raise ValueError(f"{TYPE_NAMES[packet_type]}: {error}") from error
    raise ValueError(f"no {TYPE_NAMES.get(packet_type, f'type 0x{packet_type:02x}')} packet "
                     f"carries a {type(value).__name__}")


def value_of(packet_type: int, payload: bytes) -> Value:
    """What the payload of a packet of `packet_type` holds, the inverse of payload_of().
    ValueError if the type is none of the six, the payload is not its length, or a frame's
    layout is no valid frame (fcn_tools.udpbus.decode's checks)."""
    _check_length(packet_type, payload)
    if packet_type in (FRAME_OUT, FRAME_IN):
        message = udpbus.decode(payload)
        if message is None:
            raise ValueError("not a valid frame in the UDP bus's layout")
        return message
    if packet_type == ONLINE:
        return Online(*_ONLINE.unpack(payload))
    if packet_type == SYNC:
        return Sync(*_U32.unpack(payload))
    if packet_type == SIM:
        return Sim(*_SIM.unpack(payload))
    fields = _SIM_DONE.unpack(payload)
    return SimDone(*fields[:5], fields[6], fields[7],
                   counters=dict(zip(SIM_DONE_COUNTERS, fields[8:], strict=True)), pad=fields[5])


def _check_length(packet_type: int, payload: bytes) -> None:
    """ValueError unless `packet_type` is one of the six and `payload` is its length."""
    if packet_type not in PAYLOAD_LEN:
        raise ValueError(f"packet type 0x{packet_type:02x} is none of the link's")
    if len(payload) != PAYLOAD_LEN[packet_type]:
        raise ValueError(f"{TYPE_NAMES[packet_type]} carries {PAYLOAD_LEN[packet_type]} bytes, "
                         f"not {len(payload)}")


# --------------------------------------------------------------------------------- packets


def encode_packet(packet_type: int, payload: bytes) -> bytes:
    """The wire bytes of a packet of `packet_type` with `payload`, the delimiter included:
    what cm3_link_encode() writes. ValueError for a type that is none of the six or a payload
    that is not its length."""
    _check_length(packet_type, payload)
    packet = bytes([packet_type]) + bytes(payload)
    packet += bytes([crc8(packet)])
    return cobs_encode(packet) + bytes([DELIMITER])


def encode(packet_type: int, value: Value) -> bytes:
    """The wire bytes of a packet of `packet_type` that carries `value` (payload_of())."""
    return encode_packet(packet_type, payload_of(packet_type, value))


def encode_frame(message: can.Message) -> bytes:
    """The bytes the mirror writes for `message`, delimiter included: the FRAME_OUT that
    cm3_link.c's encoder makes for a frame cm3_can.c completed. ValueError (from
    fcn_tools.udpbus.encode) for a message that is not a valid classical frame."""
    return encode(FRAME_OUT, message)


def encode_frame_in(message: can.Message) -> bytes:
    """The FRAME_IN that gives `message`, a frame from the bus, to the node."""
    return encode(FRAME_IN, message)


def encode_online(nonce: int, version: int = LINK_VERSION) -> bytes:
    """The ONLINE a node sends when its controller starts."""
    return encode(ONLINE, Online(nonce, version))


def encode_sync(nonce: int) -> bytes:
    """The SYNC that answers the ONLINE with `nonce`."""
    return encode(SYNC, Sync(nonce))


def encode_sim(sim_id: int, op: int, arg: int = 0) -> bytes:
    """A SIM packet: `op` (SIM_*) with `arg`, answered by a SIM_DONE with `sim_id`."""
    return encode(SIM, Sim(sim_id, op, arg))


class LinkError(ValueError):
    """A block that is no packet a reader takes. `kind` says which check failed, in the order
    the checks run, which is cm3_link.c's: "overlong", "cobs", "crc", "type", "length" (as
    cm3_link_result_t has them), then "direction" (a packet of a type this reader does not
    take: the epoch gate's BAD for the node's own types) and "payload" (value_of() refuses the
    payload: a FRAME_OUT or FRAME_IN whose layout is no valid frame)."""

    def __init__(self, kind: str, reason: str):
        super().__init__(reason)
        self.kind = kind


@dataclass(frozen=True)
class Packet:
    """A packet a reader took: its type, what it carries, and where its block starts in the
    stream."""
    type: int
    value: Value
    offset: int = 0


def decode_block(block: bytes, types: Collection[int] = ALL_TYPES) -> Packet:
    """The packet of one block (the bytes between two delimiters, without them), if its type is
    in `types`. LinkError, saying why, if the block is no such packet; an empty block is none
    either (a stream reader counts it apart, as not bad)."""
    if len(block) > BLOCK_MAX:
        raise LinkError("overlong", f"a block of {len(block)} bytes, longer than any packet's "
                                    f"{BLOCK_MAX}")
    try:
        packet = cobs_decode(block)
    except ValueError as error:
        raise LinkError("cobs", str(error)) from error
    if len(packet) < 2:
        raise LinkError("length", f"{len(packet)} bytes decoded, less than a type and a CRC")
    if packet[-1] != crc8(packet[:-1]):
        raise LinkError("crc", f"{len(packet)} bytes decoded, CRC 0x{packet[-1]:02x}, the bytes "
                               f"give 0x{crc8(packet[:-1]):02x}")
    packet_type, payload = packet[0], packet[1:-1]
    if packet_type not in PAYLOAD_LEN:
        raise LinkError("type", f"{len(packet)} bytes decoded, packet type 0x{packet_type:02x} "
                                f"is none of the link's")
    name = TYPE_NAMES[packet_type]
    if len(payload) != PAYLOAD_LEN[packet_type]:
        raise LinkError("length", f"{len(packet)} bytes decoded, packet type 0x{packet_type:02x} "
                                  f"({name}) carries {PAYLOAD_LEN[packet_type]} bytes, not "
                                  f"{len(payload)}")
    if packet_type not in types:
        raise LinkError("direction", f"packet type 0x{packet_type:02x} ({name}), which this "
                                     f"reader does not take")
    try:
        value = value_of(packet_type, payload)
    except ValueError as error:
        raise LinkError("payload", str(error)) from error
    return Packet(packet_type, value)


def decode_packet(block: bytes) -> can.Message:
    """The frame of one block of the mirror (the bytes between two delimiters), a FRAME_OUT.
    ValueError (a LinkError), saying why, if the block is no such packet."""
    return decode_block(block, (FRAME_OUT,)).value


@dataclass
class BadPacket:
    """A block that is no packet: where it starts in the stream and why (`kind`: LinkError's)."""
    offset: int
    reason: str
    kind: str = ""


class StreamDecoder:
    """The packets of a stream whose bytes come in pieces, as cm3_link.c's decoder takes them:
    feed() returns each block that a delimiter in the piece ended, as a Packet or a BadPacket,
    and keeps the bytes after the last delimiter for the next piece. It holds one block at most,
    BLOCK_MAX bytes of it: the rest of a longer block is counted, not kept.

    `types` are the packet types this reader takes (NODE_TO_HOST for the host's reader of the
    node); a packet of another is bad. An empty block, a lone delimiter, is neither a packet nor
    bad: it is counted in `empty`."""

    def __init__(self, types: Collection[int] = ALL_TYPES):
        self.types = frozenset(types)
        #: Bytes fed so far; packets, bad blocks and empty blocks ended so far.
        self.offset = 0
        self.packets = 0
        self.bad = 0
        self.empty = 0
        self._block = bytearray()
        self._block_len = 0  # the block's bytes so far, those past BLOCK_MAX included

    @property
    def pending(self) -> int:
        """The bytes after the last delimiter: a block not ended yet."""
        return self._block_len

    def feed(self, data: bytes) -> list[Packet | BadPacket]:
        """The blocks that `data`, the next bytes of the stream, ends, in their order."""
        out: list[Packet | BadPacket] = []
        start = 0
        while start < len(data):
            stop = data.find(DELIMITER, start)
            piece_end = len(data) if stop < 0 else stop
            self._take(data[start:piece_end])
            if stop < 0:
                break
            block_at = self.offset + stop - self._block_len
            result = self._finish(block_at)
            if result is not None:
                out.append(result)
            start = stop + 1
        self.offset += len(data)
        return out

    def _take(self, piece: bytes) -> None:
        self._block += piece[:BLOCK_MAX - len(self._block)]
        self._block_len += len(piece)

    def _finish(self, block_at: int) -> Packet | BadPacket | None:
        block, length = bytes(self._block), self._block_len
        self._block.clear()
        self._block_len = 0
        if length == 0:
            self.empty += 1
            return None
        try:
            if length > BLOCK_MAX:
                raise LinkError("overlong", f"a block of {length} bytes, longer than any "
                                            f"packet's {BLOCK_MAX}")
            packet = decode_block(block, self.types)
        except LinkError as error:
            self.bad += 1
            return BadPacket(block_at, str(error), error.kind)
        self.packets += 1
        return Packet(packet.type, packet.value, block_at)


# ---------------------------------------------------------------------------- the mirror


@dataclass
class Mirror:
    """What a stream of the node's packets held: the frames in the order the mirror wrote them,
    the node's control packets (ONLINE, SIM_DONE), the bad blocks, the empty blocks, and the
    bytes after the last delimiter (a packet the power-off cut short)."""
    frames: list[can.Message] = field(default_factory=list)
    bad: list[BadPacket] = field(default_factory=list)
    tail_bytes: int = 0
    control: list[Packet] = field(default_factory=list)
    empty: int = 0


def read(data: bytes) -> Mirror:
    """Every packet of the stream `data` (see the module's text), which the node wrote. Two
    delimiters in a row, an empty block, are counted in `empty`, not as bad: a sender that may
    have cut a packet off writes one first, so that its next packet is whole."""
    mirror = Mirror()
    decoder = StreamDecoder(NODE_TO_HOST)
    for item in decoder.feed(data):
        if isinstance(item, BadPacket):
            mirror.bad.append(item)
        elif item.type == FRAME_OUT:
            message = item.value
            message.timestamp = float(len(mirror.frames))
            mirror.frames.append(message)
        else:
            mirror.control.append(item)
    mirror.tail_bytes = decoder.pending
    mirror.empty = decoder.empty
    return mirror


def read_file(path: str | Path) -> Mirror:
    """read() of the file at `path` (the harness's uart1.bin)."""
    return read(Path(path).read_bytes())
