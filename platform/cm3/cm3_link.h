/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The packets of UART1, the Cortex-M3 node's link to the host (cm3_link.c): how they are made,
 * how a stream of bytes is cut back into them, and the epoch gate that decides which of them
 * the node may act on. No registers and no kernel: the codec runs wherever it is called, and
 * tests/cm3/test_cm3_link.c runs it in QEMU as a unit test.
 *
 * A PACKET is a type byte, the type's payload and a CRC-8/SAE-J1850 (lib/crc: init 0xFF,
 * xorout 0xFF) of the type and the payload. Each type has one payload length; a packet of any
 * other length is bad. The types of the two directions differ, so that a packet echoed back
 * to its sender is bad there too.
 *
 *     type                 dir          payload, little-endian                  bytes  wire
 *     0x01 FRAME_OUT       node->host   a frame, the 16-byte layout below          16    20
 *     0x02 ONLINE          node->host   nonce u32, link version u8                  5     9
 *     0x03 SIM_DONE        node->host   id u8, op u8, ok u8, state u8, fault u8,   58    62
 *                                       pad u8, tec u16, rec u16, 12 x u32
 *     0x11 FRAME_IN        host->node   a frame, the 16-byte layout below          16    20
 *     0x12 SYNC            host->node   nonce u32                                   4     8
 *     0x13 SIM             host->node   id u8, op u8, arg u32                       6    10
 *
 * The 16-byte layout of a frame is the UDP bus's (platform/posix/can_backend.h): can_id
 * (bits 0..28 the identifier, bit 30 remote request, bit 31 extended identifier), the length
 * 0..8, three zero bytes, 8 data bytes, those past the length (all of a remote frame's) zero.
 * A FRAME_OUT is, byte for byte, the packet the Phase-7 mirror wrote (cm3_can.h, THE MIRROR).
 *
 * ON THE WIRE a packet is COBS-encoded (Cheshire and Baker, 1999), which leaves no zero byte in
 * it, and followed by one zero byte, the delimiter: CM3_LINK_OVERHEAD bytes more than the
 * payload (type, CRC, COBS's code byte, delimiter), as no packet holds a run of 254 non-zero
 * bytes. A reader that starts in the middle of the stream, or after a packet that was cut off,
 * loses what is before the next delimiter: the decoder reports that block as bad, and the next
 * one decodes. A lone delimiter is an empty block, which is not bad: a sender that may have cut
 * a packet off (a node at reset) writes one first, so that its next packet is whole.
 *
 * THE EPOCH GATE. The node sends ONLINE with a nonce when it starts and acts on nothing before
 * the host answers SYNC with that nonce: every block before it, whole or not, is stale (bytes
 * the host wrote before the node reset, which the socket kept) and is dropped and counted as
 * such, not as bad. Once open, the gate delivers FRAME_IN and SIM and ignores every further
 * SYNC. A packet of the node's own direction is bad whether the gate is open or not.
 */
#ifndef FCN_CM3_LINK_H
#define FCN_CM3_LINK_H

#include <stdbool.h>
#include <stdint.h>

#include "can/can_frame.h"

/** The packet types (byte 0 of a packet). */
#define CM3_LINK_FRAME_OUT 0x01U /**< node->host: a frame the node's controller sent */
#define CM3_LINK_ONLINE    0x02U /**< node->host: the controller started; nonce, version */
#define CM3_LINK_SIM_DONE  0x03U /**< node->host: a SIM command applied, and the state after */
#define CM3_LINK_FRAME_IN  0x11U /**< host->node: a frame from the bus */
#define CM3_LINK_SYNC      0x12U /**< host->node: everything after this is live */
#define CM3_LINK_SIM       0x13U /**< host->node: simulation control of the bus */

/** The payload of each type, in bytes. */
#define CM3_LINK_LAYOUT_BYTES    16U
#define CM3_LINK_ONLINE_BYTES    5U
#define CM3_LINK_SIM_DONE_BYTES  58U
#define CM3_LINK_SYNC_BYTES      4U
#define CM3_LINK_SIM_BYTES       6U
#define CM3_LINK_SIM_DONE_COUNTS 12U /**< the u32 counters at the end of a SIM_DONE */

/** The operations of a SIM (its byte 1, echoed in the SIM_DONE): report the controller's state;
 *  set a bus fault (arg: lib/can's can_bus_fault_t, 0 none, 1 short, 2 dominant, 3 no ack);
 *  destroy the next `arg` transmission attempts, or received frames (arg at least 1). */
#define CM3_LINK_SIM_STATUS    0U
#define CM3_LINK_SIM_FAULT     1U
#define CM3_LINK_SIM_INJECT_TX 2U
#define CM3_LINK_SIM_INJECT_RX 3U

/** The link version ONLINE carries. */
#define CM3_LINK_VERSION 1U

/** Bytes on the wire beyond the payload: type, CRC, COBS's code byte, the delimiter. */
#define CM3_LINK_OVERHEAD 4U

/** The largest payload, packet (type, payload, CRC) and wire form (with the delimiter). */
#define CM3_LINK_PAYLOAD_MAX CM3_LINK_SIM_DONE_BYTES
#define CM3_LINK_PACKET_MAX  (CM3_LINK_PAYLOAD_MAX + 2U)
#define CM3_LINK_WIRE_MAX    (CM3_LINK_PAYLOAD_MAX + CM3_LINK_OVERHEAD)

/** A packet as the decoder gives it: its type and payload; the CRC has been checked. */
typedef struct {
    uint8_t type;
    uint32_t payload_bytes; /**< cm3_link_payload_bytes(type) */
    uint8_t payload[CM3_LINK_PAYLOAD_MAX];
} cm3_link_packet_t;

/** What one byte did to the decoder. */
typedef enum {
    CM3_LINK_MORE = 0,     /**< no block ended: the byte is part of one */
    CM3_LINK_PACKET,       /**< a block ended and is a packet: out holds it */
    CM3_LINK_EMPTY,        /**< a lone delimiter, an empty block: not bad */
    CM3_LINK_BAD_COBS,     /**< a block ended inside a run: no COBS encoding of anything */
    CM3_LINK_BAD_OVERLONG, /**< a block longer than any packet's */
    CM3_LINK_BAD_CRC,      /**< the CRC does not hold */
    CM3_LINK_BAD_TYPE,     /**< the CRC holds; the type is none of the six */
    CM3_LINK_BAD_LENGTH    /**< not the type's length, or less than a type and a CRC */
} cm3_link_result_t;

/** The streaming decoder: one per direction a reader receives. Undo COBS as the bytes come, so
 *  that it holds one packet's bytes at most. */
typedef struct {
    uint8_t packet[CM3_LINK_PACKET_MAX]; /**< the bytes decoded so far */
    uint32_t length;                     /**< how many */
    uint32_t run_left; /**< bytes left in the current COBS run; 0: the next is a code byte */
    uint8_t code;      /**< the current run's code byte; 0 before the block's first */
    bool overlong;     /**< the block outgrew packet[]: the rest of it is skipped */
} cm3_link_decoder_t;

/** What the gate makes of a decoder result. */
typedef enum {
    CM3_LINK_GATE_NONE = 0, /**< no block, or an empty one: nothing to do or count */
    CM3_LINK_GATE_STALE,    /**< before SYNC(nonce): dropped; count it as received before sync */
    CM3_LINK_GATE_OPENED,   /**< the SYNC that opened the gate */
    CM3_LINK_GATE_DELIVER,  /**< open, a FRAME_IN or a SIM: act on it */
    CM3_LINK_GATE_IGNORED,  /**< open, a SYNC: nothing to do */
    CM3_LINK_GATE_BAD       /**< a bad block once open, or a packet of the node's direction */
} cm3_link_verdict_t;

/** The epoch gate of one start of the node. */
typedef struct {
    uint32_t nonce; /**< the nonce of this start's ONLINE */
    bool open;      /**< SYNC(nonce) has been received */
} cm3_link_gate_t;

/** The payload length of `type`, 0 for a byte that is no type (every type has a payload). */
uint32_t cm3_link_payload_bytes(uint8_t type);

/** `value` little-endian into out[0..3], and back. */
void cm3_link_put_u32(uint8_t out[4], uint32_t value);
uint32_t cm3_link_get_u32(const uint8_t in[4]);

/** A frame in the 16-byte layout, as can_udp_encode() writes it: the identifier masked to 29
 *  bits, the length capped at 8 and no data bytes for a remote frame. */
void cm3_link_frame_to_layout(const can_frame_t *frame, uint8_t layout[CM3_LINK_LAYOUT_BYTES]);

/** The frame of a layout, with can_udp_decode()'s checks: false, and `frame` untouched, for an
 *  error flag (bit 29), a length above 8, a base identifier above 0x7FF, or a non-zero byte the
 *  layout keeps zero. */
bool cm3_link_layout_to_frame(const uint8_t layout[CM3_LINK_LAYOUT_BYTES], can_frame_t *frame);

/** A packet of `type` with `payload` into `wire`, the delimiter included. Returns the bytes
 *  written, payload_bytes + CM3_LINK_OVERHEAD, or 0, writing nothing, if `type` is none of the
 *  six or `payload_bytes` is not its length. */
uint32_t cm3_link_encode(uint8_t type, const uint8_t *payload, uint32_t payload_bytes,
                         uint8_t wire[CM3_LINK_WIRE_MAX]);

/** A decoder at the start of a block. */
void cm3_link_decoder_init(cm3_link_decoder_t *decoder);

/** One byte of the stream. When it ends a block (it is the delimiter), the block's result;
 *  for CM3_LINK_PACKET the packet is in `out`, which is not written otherwise. The decoder is
 *  then at the start of the next block, whatever the result. */
cm3_link_result_t cm3_link_decoder_push(cm3_link_decoder_t *decoder, uint8_t byte,
                                        cm3_link_packet_t *out);

/** True for the results that are bad blocks. */
bool cm3_link_is_bad(cm3_link_result_t result);

/** A closed gate for the start whose ONLINE carries `nonce`. */
void cm3_link_gate_init(cm3_link_gate_t *gate, uint32_t nonce);

/** The gate's verdict on a decoder result (and, for CM3_LINK_PACKET, its packet); a SYNC with
 *  the gate's nonce opens it. */
cm3_link_verdict_t cm3_link_gate_admit(cm3_link_gate_t *gate, cm3_link_result_t result,
                                       const cm3_link_packet_t *packet);

#endif /* FCN_CM3_LINK_H */
