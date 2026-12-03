# SPDX-License-Identifier: MIT
"""Read the CAN mirror of the Cortex-M3 build: the frames the node transmitted, from UART1.

QEMU's mps2-an385 has no CAN controller, so the node on the M3 runs over a stand-in
(platform/cm3/cm3_can.c) that completes every frame and writes each one it completed with
TX_DONE to UART1, which the target harness puts into a file (fcn_tools.qemu: uart1.bin). This
module turns that file back into frames, as python-can's can.Message, which the DBC decoder and
its E2E check take as they take a frame from the bus:

    from fcn_tools import canmirror
    from fcn_tools.decode import Decoder
    mirror = canmirror.read_file("run1/uart1.bin")
    decoder = Decoder()
    frames = [decoder.decode(message) for message in mirror.frames]

THE FORMAT (platform/cm3/cm3_can.h, THE MIRROR). A packet is 18 bytes before encoding:

    0       type     PACKET_TX (0x01): a frame the node transmitted
    1..16   frame    the 16-byte layout of the UDP bus (platform/posix/can_backend.h), which
                     fcn_tools.udpbus.decode() reads, with its checks
    17      crc      CRC-8/SAE-J1850 (init 0xFF, final XOR 0xFF) of bytes 0..16

encoded with COBS, which leaves no zero byte in it, and followed by one zero byte, the
delimiter: WIRE_LEN bytes per frame. The file holds the packets of one QEMU process, every reset
of the board included. A packet cut off by a reset, or the guest's UART1 written mid-packet by
anything else, ends in a block that does not decode or whose CRC does not hold: it is counted as
bad, with its offset and why, never turned into a frame. Bytes after the last delimiter are a
packet the power-off (the harness's kill) cut short: counted as the tail, not as bad.

There is no time on the wire: a message's timestamp is its position in the stream (0.0, 1.0,
...), which keeps the order and says nothing about when it was sent. QEMU's times are never
figures anyway (fcn_tools.qemu).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import can

from . import e2e, udpbus

#: Byte 0 of a packet: a frame the node transmitted (CM3_CAN_MIRROR_TX).
PACKET_TX = 0x01
#: Bytes of a packet before encoding (CM3_CAN_MIRROR_PACKET) and on the wire with COBS's code
#: byte and the delimiter (CM3_CAN_MIRROR_WIRE).
PACKET_LEN = 18
WIRE_LEN = 20
#: The frame inside a packet: the UDP bus's layout.
FRAME_LEN = udpbus.DATAGRAM_LEN
DELIMITER = 0x00

assert PACKET_LEN == 1 + FRAME_LEN + 1


def crc8(data: bytes) -> int:
    """CRC-8/SAE-J1850 of `data` as lib/crc computes the mirror's (init 0xFF, final XOR 0xFF):
    AUTOSAR's Crc_CalculateCRC8, which fcn_tools.e2e has."""
    return e2e.crc_calculate_crc8(data, 0, True)


# ----------------------------------------------------------------------------------- COBS


def cobs_encode(data: bytes) -> bytes:
    """`data` in COBS (Cheshire and Baker, 1999), without the delimiter: each run of non-zero
    bytes after a code byte that is its length plus one, a code byte 0xFF for a run of 254 that
    no zero byte ends. The encoder of cm3_can.c for the packets it makes (18 bytes, so never a
    run of 254)."""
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


# --------------------------------------------------------------------------------- packets


def encode_frame(message: can.Message) -> bytes:
    """The bytes the mirror writes for `message`, delimiter included: what cm3_can.c writes for
    a frame it completed. ValueError (from fcn_tools.udpbus.encode) for a message that is not a
    valid classical frame."""
    packet = bytes([PACKET_TX]) + udpbus.encode(message)
    packet += bytes([crc8(packet)])
    return cobs_encode(packet) + bytes([DELIMITER])


def decode_packet(block: bytes) -> can.Message:
    """The frame of one block (the bytes between two delimiters). ValueError, saying why, if
    the block is no packet of the mirror."""
    packet = cobs_decode(block)
    if len(packet) != PACKET_LEN:
        raise ValueError(f"{len(packet)} bytes decoded, a packet has {PACKET_LEN}")
    if packet[-1] != crc8(packet[:-1]):
        raise ValueError(f"CRC 0x{packet[-1]:02x}, the bytes give 0x{crc8(packet[:-1]):02x}")
    if packet[0] != PACKET_TX:
        raise ValueError(f"packet type 0x{packet[0]:02x}, not 0x{PACKET_TX:02x}")
    message = udpbus.decode(packet[1:1 + FRAME_LEN])
    if message is None:
        raise ValueError("not a valid frame in the UDP bus's layout")
    return message


@dataclass
class BadPacket:
    """A block that is no packet: where it starts in the stream and why."""
    offset: int
    reason: str


@dataclass
class Mirror:
    """What a stream held: the frames in the order the mirror wrote them, the bad blocks, and
    the bytes after the last delimiter (a packet the power-off cut short)."""
    frames: list[can.Message] = field(default_factory=list)
    bad: list[BadPacket] = field(default_factory=list)
    tail_bytes: int = 0


def read(data: bytes) -> Mirror:
    """Every packet of the stream `data` (see the module's text). Two delimiters in a row, an
    empty block, are skipped: the mirror never writes one, but a reader that starts in the
    middle of a stream re-synchronises at a delimiter that way."""
    mirror = Mirror()
    offset = 0
    end = data.rfind(bytes([DELIMITER]))
    mirror.tail_bytes = len(data) - (end + 1)
    while offset <= end:
        stop = data.index(DELIMITER, offset)
        block = data[offset:stop]
        if block:
            try:
                message = decode_packet(block)
            except ValueError as error:
                mirror.bad.append(BadPacket(offset, str(error)))
            else:
                message.timestamp = float(len(mirror.frames))
                mirror.frames.append(message)
        offset = stop + 1
    return mirror


def read_file(path: str | Path) -> Mirror:
    """read() of the file at `path` (the harness's uart1.bin)."""
    return read(Path(path).read_bytes())
