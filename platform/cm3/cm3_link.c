/* SPDX-License-Identifier: MIT */
/* The packets of UART1, their decoder and the epoch gate (cm3_link.h). */
#include "cm3_link.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "can/can_frame.h"
#include "crc/crc.h"

/* COBS needs a code byte 0xFF, a run of 254 bytes with no zero after it, only for longer
 * blocks: below that, a packet of n bytes is n + 1 on the wire before the delimiter. */
_Static_assert(CM3_LINK_PACKET_MAX < 254U, "no packet holds a run of 254 non-zero bytes");
_Static_assert(CM3_LINK_SIM_DONE_BYTES == (6U + 2U + 2U + (4U * CM3_LINK_SIM_DONE_COUNTS)),
               "SIM_DONE: six bytes, TEC and REC, the counters");

/* The layout's can_id word (platform/posix/can_backend.h). */
#define LAYOUT_ID_MASK 0x1FFFFFFFU
#define LAYOUT_ERR     0x20000000U
#define LAYOUT_RTR     0x40000000U
#define LAYOUT_EXT     0x80000000U
/* Byte offsets in the layout. */
#define LAYOUT_LENGTH  4U
#define LAYOUT_PAD_END 8U /* bytes 5..7 are zero */
#define LAYOUT_DATA    8U

uint32_t cm3_link_payload_bytes(uint8_t type)
{
    uint32_t bytes = 0U;

    switch (type) {
    case CM3_LINK_FRAME_OUT:
    case CM3_LINK_FRAME_IN:
        bytes = CM3_LINK_LAYOUT_BYTES;
        break;
    case CM3_LINK_ONLINE:
        bytes = CM3_LINK_ONLINE_BYTES;
        break;
    case CM3_LINK_SIM_DONE:
        bytes = CM3_LINK_SIM_DONE_BYTES;
        break;
    case CM3_LINK_SYNC:
        bytes = CM3_LINK_SYNC_BYTES;
        break;
    case CM3_LINK_SIM:
        bytes = CM3_LINK_SIM_BYTES;
        break;
    default:
        /* no type */
        break;
    }

    return bytes;
}

void cm3_link_put_u32(uint8_t out[4], uint32_t value)
{
    out[0] = (uint8_t)(value & 0xFFU);
    out[1] = (uint8_t)((value >> 8U) & 0xFFU);
    out[2] = (uint8_t)((value >> 16U) & 0xFFU);
    out[3] = (uint8_t)((value >> 24U) & 0xFFU);
}

uint32_t cm3_link_get_u32(const uint8_t in[4])
{
    return (uint32_t)in[0] | ((uint32_t)in[1] << 8U) | ((uint32_t)in[2] << 16U) |
           ((uint32_t)in[3] << 24U);
}

/* -------------------------------------------------------------------------------- the layout */

void cm3_link_frame_to_layout(const can_frame_t *frame, uint8_t layout[CM3_LINK_LAYOUT_BYTES])
{
    const bool remote = (frame->flags & CAN_FLAG_RTR) != 0U;
    const uint8_t length = (frame->dlc <= CAN_MAX_DLC) ? frame->dlc : (uint8_t)CAN_MAX_DLC;
    uint32_t can_id = frame->id & LAYOUT_ID_MASK;

    if ((frame->flags & CAN_FLAG_EXT) != 0U) {
        can_id |= LAYOUT_EXT;
    }
    if (remote) {
        can_id |= LAYOUT_RTR;
    }

    for (uint32_t i = 0U; i < CM3_LINK_LAYOUT_BYTES; i++) {
        layout[i] = 0U;
    }
    cm3_link_put_u32(layout, can_id);
    layout[LAYOUT_LENGTH] = length;
    if (!remote) {
        for (uint32_t i = 0U; i < (uint32_t)length; i++) {
            layout[LAYOUT_DATA + i] = frame->data[i];
        }
    }
}

bool cm3_link_layout_to_frame(const uint8_t layout[CM3_LINK_LAYOUT_BYTES], can_frame_t *frame)
{
    const uint32_t can_id = cm3_link_get_u32(layout);
    const bool extended = (can_id & LAYOUT_EXT) != 0U;
    const bool remote = (can_id & LAYOUT_RTR) != 0U;
    const uint32_t id = can_id & LAYOUT_ID_MASK;
    const uint8_t length = layout[LAYOUT_LENGTH];
    bool valid = ((can_id & LAYOUT_ERR) == 0U) && (length <= CAN_MAX_DLC) &&
                 (extended || (id <= CAN_ID_STD_MAX));

    for (uint32_t i = LAYOUT_LENGTH + 1U; i < LAYOUT_PAD_END; i++) {
        valid = valid && (layout[i] == 0U);
    }
    if (valid) {
        /* One encoding per frame: the bytes past the length, and all data bytes of a remote
         * frame, are zero. */
        const uint32_t used = remote ? 0U : (uint32_t)length;

        for (uint32_t i = used; i < CAN_MAX_DLC; i++) {
            valid = valid && (layout[LAYOUT_DATA + i] == 0U);
        }
    }
    if (valid) {
        frame->id = id;
        frame->flags = (uint8_t)((extended ? CAN_FLAG_EXT : 0U) | (remote ? CAN_FLAG_RTR : 0U));
        frame->dlc = length;
        for (uint32_t i = 0U; i < CAN_MAX_DLC; i++) {
            frame->data[i] = remote ? 0U : layout[LAYOUT_DATA + i];
        }
    }

    return valid;
}

/* -------------------------------------------------------------------------------- the encoder */

uint32_t cm3_link_encode(uint8_t type, const uint8_t *payload, uint32_t payload_bytes,
                         uint8_t wire[CM3_LINK_WIRE_MAX])
{
    const uint32_t expected = cm3_link_payload_bytes(type);
    uint32_t out = 0U;

    if ((expected != 0U) && (payload_bytes == expected)) {
        uint8_t packet[CM3_LINK_PACKET_MAX];
        const uint32_t length = payload_bytes + 2U;
        uint32_t code_at = 0U;
        uint8_t code = 1U;

        packet[0] = type;
        for (uint32_t i = 0U; i < payload_bytes; i++) {
            packet[1U + i] = payload[i];
        }
        packet[length - 1U] =
            (uint8_t)(crc8_j1850_update(CRC8_J1850_INIT, packet, (size_t)length - 1U) ^
                      CRC8_J1850_XOROUT);

        /* COBS: each run of non-zero bytes after a code byte that is its length plus one; a
         * zero byte of the packet ends a run, the delimiter the last one. */
        out = 1U;
        for (uint32_t i = 0U; i < length; i++) {
            if (packet[i] == 0U) {
                wire[code_at] = code;
                code_at = out;
                out++;
                code = 1U;
            } else {
                wire[out] = packet[i];
                out++;
                code++;
            }
        }
        wire[code_at] = code;
        wire[out] = 0U;
        out++;
    }

    return out;
}

/* -------------------------------------------------------------------------------- the decoder */

void cm3_link_decoder_init(cm3_link_decoder_t *decoder)
{
    decoder->length = 0U;
    decoder->run_left = 0U;
    decoder->code = 0U;
    decoder->overlong = false;
}

/* A byte of the packet, unless the block has outgrown every packet. */
static void append(cm3_link_decoder_t *decoder, uint8_t byte)
{
    if (decoder->length < CM3_LINK_PACKET_MAX) {
        decoder->packet[decoder->length] = byte;
        decoder->length++;
    } else {
        decoder->overlong = true;
    }
}

/* A byte of a block (never the delimiter). */
static void take(cm3_link_decoder_t *decoder, uint8_t byte)
{
    if (decoder->overlong) {
        /* skipped to the delimiter */
    } else if (decoder->run_left == 0U) {
        /* A code byte. The run before it was ended by a zero byte of the packet, unless it was
         * a full run of 254 (code 0xFF) or there was none. */
        if ((decoder->code != 0U) && (decoder->code != 0xFFU)) {
            append(decoder, 0U);
        }
        decoder->code = byte;
        decoder->run_left = (uint32_t)byte - 1U;
    } else {
        append(decoder, byte);
        decoder->run_left--;
    }
}

/* The result of the block that the delimiter ended. */
static cm3_link_result_t finish(const cm3_link_decoder_t *decoder, cm3_link_packet_t *out)
{
    cm3_link_result_t result = CM3_LINK_PACKET;
    const uint32_t length = decoder->length;

    if (decoder->overlong) {
        result = CM3_LINK_BAD_OVERLONG;
    } else if (decoder->code == 0U) {
        result = CM3_LINK_EMPTY;
    } else if (decoder->run_left != 0U) {
        result = CM3_LINK_BAD_COBS;
    } else if ((length >= 2U) &&
               (decoder->packet[length - 1U] !=
                (uint8_t)(crc8_j1850_update(CRC8_J1850_INIT, decoder->packet, (size_t)length - 1U) ^
                          CRC8_J1850_XOROUT))) {
        result = CM3_LINK_BAD_CRC;
    } else if ((length >= 2U) && (cm3_link_payload_bytes(decoder->packet[0]) == 0U)) {
        result = CM3_LINK_BAD_TYPE;
    } else if ((length < 2U) || ((length - 2U) != cm3_link_payload_bytes(decoder->packet[0]))) {
        result = CM3_LINK_BAD_LENGTH; /* the type's, or not even a type and a CRC */
    } else {
        out->type = decoder->packet[0];
        out->payload_bytes = length - 2U;
        for (uint32_t i = 0U; i < out->payload_bytes; i++) {
            out->payload[i] = decoder->packet[1U + i];
        }
    }

    return result;
}

cm3_link_result_t cm3_link_decoder_push(cm3_link_decoder_t *decoder, uint8_t byte,
                                        cm3_link_packet_t *out)
{
    cm3_link_result_t result = CM3_LINK_MORE;

    if (byte == 0U) {
        result = finish(decoder, out);
        cm3_link_decoder_init(decoder);
    } else {
        take(decoder, byte);
    }

    return result;
}

bool cm3_link_is_bad(cm3_link_result_t result)
{
    return (result != CM3_LINK_MORE) && (result != CM3_LINK_PACKET) && (result != CM3_LINK_EMPTY);
}

/* ------------------------------------------------------------------------------ the epoch gate */

void cm3_link_gate_init(cm3_link_gate_t *gate, uint32_t nonce)
{
    gate->nonce = nonce;
    gate->open = false;
}

/* The node's own types: never received by it. */
static bool node_to_host(uint8_t type)
{
    return (type == CM3_LINK_FRAME_OUT) || (type == CM3_LINK_ONLINE) || (type == CM3_LINK_SIM_DONE);
}

cm3_link_verdict_t cm3_link_gate_admit(cm3_link_gate_t *gate, cm3_link_result_t result,
                                       const cm3_link_packet_t *packet)
{
    cm3_link_verdict_t verdict = CM3_LINK_GATE_NONE;

    if ((result == CM3_LINK_MORE) || (result == CM3_LINK_EMPTY)) {
        /* nothing ended, or nothing was in the block */
    } else if (result != CM3_LINK_PACKET) {
        /* Before SYNC a bad block is stale like any other: the node may have started reading
         * in the middle of a packet the host wrote before the reset. */
        verdict = gate->open ? CM3_LINK_GATE_BAD : CM3_LINK_GATE_STALE;
    } else if (node_to_host(packet->type)) {
        verdict = CM3_LINK_GATE_BAD;
    } else if (packet->type == CM3_LINK_SYNC) {
        if (gate->open) {
            verdict = CM3_LINK_GATE_IGNORED;
        } else if (cm3_link_get_u32(packet->payload) == gate->nonce) {
            gate->open = true;
            verdict = CM3_LINK_GATE_OPENED;
        } else {
            verdict = CM3_LINK_GATE_STALE; /* the SYNC of an earlier start */
        }
    } else {
        verdict = gate->open ? CM3_LINK_GATE_DELIVER : CM3_LINK_GATE_STALE;
    }

    return verdict;
}
