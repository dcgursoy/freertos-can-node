/* SPDX-License-Identifier: MIT */
/*
 * The packets of UART1 (platform/cm3/cm3_link.c), in QEMU: the encoder and the decoder against a
 * table of vectors, the fixed length of each type, what the decoder makes of a cut, a corrupt or
 * an overlong block, the 16-byte layout of a frame, and the epoch gate.
 *
 * THE VECTORS are the one table of the link's wire bytes. They were computed with
 * fcn_tools.canmirror's COBS encoder and fcn_tools.e2e's CRC-8, not with the code under test, and
 * tests/python/test_canlink_vectors.py reads them from this file, between the BEGIN and END
 * marker lines, and checks them against the Python side, so the two sides cannot drift apart.
 * Each entry is
 *
 *     {"<name>", 0x<type>U, "<payload>", "<wire>"},
 *
 * the payload and the wire bytes (the delimiter included) in lower-case hex, each one string
 * literal or several adjacent ones that C joins, laid out by clang-format: a reader ignores the
 * white space between the tokens. The FRAME_OUT vectors are also the bytes the Phase-7 mirror
 * wrote for their frames (canmirror.encode_frame()). In frame_in_crc_zero and frame_out_crc_zero
 * one data byte (0x10, 0x35) was searched for with canmirror so that the packet's CRC is 0x00:
 * COBS's trailing-zero case, a block that ends with the code byte 0x01.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "can/can_frame.h"
#include "cm3_link.h"
#include "crc/crc.h"
#include "unity.h"

typedef struct {
    const char *name;
    uint8_t type;
    const char *payload; /* hex */
    const char *wire;    /* hex, the delimiter included */
} vector_t;

static const vector_t s_vectors[] = {
    /* BEGIN LINK VECTORS (tests/python/test_canlink_vectors.py) */
    {"frame_out_base", 0x01U, "23010000030000001122330000000000",
     "040123010102030101041122330101010102ba00"},
    {"frame_out_extended", 0x01U, "10f1da98080000000102030405060708",
     "070110f1da980801010a01020304050607080200"},
    {"frame_out_remote", 0x01U, "ff070040020000000000000000000000",
     "0401ff070340020101010101010101010102c200"},
    {"frame_out_empty", 0x01U, "00000000000000000000000000000000",
     "020101010101010101010101010101010102ed00"},
    {"frame_in_uds", 0x11U, "e0070000080000000322fd0000000000",
     "0411e0070102080101040322fd0101010102e100"},
    {"frame_in_crc_zero", 0x11U, "e0070000080000000322f11000000000",
     "0411e0070102080101050322f110010101010100"},
    {"frame_out_crc_zero", 0x01U, "e8070000030000000210350000000000",
     "0401e80701020301010402103501010101010100"},
    {"online", 0x02U, "7856341201", "080278563412017a00"},
    {"online_zero_nonce", 0x02U, "0000000001", "020201010103016700"},
    {"sim_done", 0x03U,
     "0701010103008000000001000000020000000300000004000000050000000600"
     "00000700000008000000090000000a0000000b0000000c000000",
     "0703070101010302800101020101010202010102030101020401010205010102"
     "060101020701010208010102090101020a0101020b0101020c010102b800"},
    {"sim_done_no_zero", 0x03U,
     "ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
     "ffffffffffffffffffffffffffffffffffffffffffffffffffff",
     "3d03ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff"
     "ffffffffffffffffffffffffffffffffffffffffffffffffffffffff5800"},
    {"sync", 0x12U, "efbeadde", "0712efbeadde9100"},
    {"sync_zero_nonce", 0x12U, "00000000", "0212010101022a00"},
    {"sim_inject_tx", 0x13U, "020220000000", "05130202200101024600"},
    /* END LINK VECTORS */
};

#define VECTORS (sizeof(s_vectors) / sizeof(s_vectors[0]))

/* The frames of the frame vectors, by name. */
typedef struct {
    const char *name;
    can_frame_t frame;
} frame_vector_t;

static const frame_vector_t s_frames[] = {
    {"frame_out_base", {.id = 0x123U, .flags = 0U, .dlc = 3U, .data = {0x11U, 0x22U, 0x33U}}},
    {"frame_out_extended",
     {.id = 0x18DAF110U,
      .flags = CAN_FLAG_EXT,
      .dlc = 8U,
      .data = {1U, 2U, 3U, 4U, 5U, 6U, 7U, 8U}}},
    {"frame_out_remote", {.id = 0x7FFU, .flags = CAN_FLAG_RTR, .dlc = 2U, .data = {0U}}},
    {"frame_out_empty", {.id = 0x000U, .flags = 0U, .dlc = 0U, .data = {0U}}},
    {"frame_in_uds", {.id = 0x7E0U, .flags = 0U, .dlc = 8U, .data = {0x03U, 0x22U, 0xFDU}}},
    {"frame_in_crc_zero",
     {.id = 0x7E0U, .flags = 0U, .dlc = 8U, .data = {0x03U, 0x22U, 0xF1U, 0x10U}}},
    {"frame_out_crc_zero", {.id = 0x7E8U, .flags = 0U, .dlc = 3U, .data = {0x02U, 0x10U, 0x35U}}},
};

#define FRAMES (sizeof(s_frames) / sizeof(s_frames[0]))

/* The six types, their payload lengths and their wire lengths (cm3_link.h's table). */
static const uint8_t s_types[] = {CM3_LINK_FRAME_OUT, CM3_LINK_ONLINE, CM3_LINK_SIM_DONE,
                                  CM3_LINK_FRAME_IN,  CM3_LINK_SYNC,   CM3_LINK_SIM};
static const uint32_t s_type_payload[] = {16U, 5U, 58U, 16U, 4U, 6U};
static const uint32_t s_type_wire[] = {20U, 9U, 62U, 20U, 8U, 10U};

#define TYPES (sizeof(s_types) / sizeof(s_types[0]))

/* Room for any block a test feeds, a stream of several. */
#define STREAM_MAX 512U

void setUp(void)
{
}

void tearDown(void)
{
}

/* ------------------------------------------------------------------------------------ helpers */

static uint8_t hex_digit(char c)
{
    uint8_t value = 0U;

    if ((c >= '0') && (c <= '9')) {
        value = (uint8_t)(c - '0');
    } else if ((c >= 'a') && (c <= 'f')) {
        value = (uint8_t)((c - 'a') + 10);
    } else {
        TEST_FAIL_MESSAGE("a vector's hex has a character that is no lower-case hex digit");
    }

    return value;
}

/* The bytes of `hex` into out[]; their count. */
static uint32_t from_hex(const char *hex, uint8_t *out, uint32_t capacity)
{
    uint32_t n = 0U;

    while ((hex[2U * n] != '\0') && (hex[(2U * n) + 1U] != '\0')) {
        TEST_ASSERT_LESS_THAN_UINT32(capacity, n);
        out[n] = (uint8_t)((hex_digit(hex[2U * n]) << 4U) | hex_digit(hex[(2U * n) + 1U]));
        n++;
    }
    TEST_ASSERT_EQUAL_INT_MESSAGE('\0', hex[2U * n], "a vector's hex has an odd length");

    return n;
}

/* The test's own encoder for ANY bytes, malformed packets included: a CRC (if asked) after
 * them, COBS, the delimiter. cm3_link_encode() makes only well-formed packets. */
static uint32_t wire_of(const uint8_t *bytes, uint32_t n, bool append_crc, uint8_t *wire)
{
    uint8_t packet[CM3_LINK_PACKET_MAX + 8U];
    uint32_t length = n;
    uint32_t code_at = 0U;
    uint32_t out = 1U;
    uint8_t code = 1U;

    TEST_ASSERT_LESS_THAN_UINT32(sizeof(packet), n + 1U);
    for (uint32_t i = 0U; i < n; i++) {
        packet[i] = bytes[i];
    }
    if (append_crc) {
        packet[length] =
            (uint8_t)(crc8_j1850_update(CRC8_J1850_INIT, packet, length) ^ CRC8_J1850_XOROUT);
        length++;
    }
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

    return out + 1U;
}

/* What a stream of bytes gave: the results of the blocks that ended, and the packets. */
typedef struct {
    cm3_link_result_t results[16];
    cm3_link_packet_t packets[16];
    uint32_t blocks; /* results[] used */
    uint32_t bad;    /* of them bad */
    uint32_t empty;  /* of them empty */
    uint32_t packets_n;
} fed_t;

static void feed(cm3_link_decoder_t *decoder, const uint8_t *bytes, uint32_t n, fed_t *fed)
{
    for (uint32_t i = 0U; i < n; i++) {
        cm3_link_packet_t packet = {0};
        const cm3_link_result_t result = cm3_link_decoder_push(decoder, bytes[i], &packet);

        if (result != CM3_LINK_MORE) {
            TEST_ASSERT_LESS_THAN_UINT32(16U, fed->blocks);
            fed->results[fed->blocks] = result;
            fed->blocks++;
            if (result == CM3_LINK_PACKET) {
                fed->packets[fed->packets_n] = packet;
                fed->packets_n++;
            } else if (result == CM3_LINK_EMPTY) {
                fed->empty++;
            } else {
                TEST_ASSERT_TRUE(cm3_link_is_bad(result));
                fed->bad++;
            }
        }
    }
}

/* The one block of `wire`: its result, and the packet if there is one. */
static cm3_link_result_t decode_one(const uint8_t *wire, uint32_t n, cm3_link_packet_t *out)
{
    cm3_link_decoder_t decoder;
    fed_t fed = {0};

    cm3_link_decoder_init(&decoder);
    feed(&decoder, wire, n, &fed);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(1U, fed.blocks, "not one block");
    TEST_ASSERT_EQUAL_HEX8_MESSAGE(0U, wire[n - 1U], "the block does not end with the delimiter");
    if (fed.packets_n == 1U) {
        *out = fed.packets[0];
    }

    return fed.results[0];
}

static const vector_t *vector_named(const char *name)
{
    const vector_t *found = NULL;

    for (uint32_t i = 0U; i < VECTORS; i++) {
        const char *a = s_vectors[i].name;
        const char *b = name;

        while ((*a != '\0') && (*a == *b)) {
            a++;
            b++;
        }
        if (*a == *b) {
            found = &s_vectors[i];
        }
    }
    TEST_ASSERT_NOT_NULL_MESSAGE(found, name);

    return found;
}

/* The wire bytes of the vector `name`; their count. */
static uint32_t wire_named(const char *name, uint8_t *wire)
{
    return from_hex(vector_named(name)->wire, wire, CM3_LINK_WIRE_MAX);
}

/* A packet of `type` with `payload`, as the decoder gives it. */
static cm3_link_packet_t packet_of(uint8_t type, const uint8_t *payload)
{
    cm3_link_packet_t packet = {.type = type, .payload_bytes = cm3_link_payload_bytes(type)};

    for (uint32_t i = 0U; i < packet.payload_bytes; i++) {
        packet.payload[i] = payload[i];
    }

    return packet;
}

static cm3_link_packet_t sync_of(uint32_t nonce)
{
    uint8_t payload[CM3_LINK_SYNC_BYTES];

    cm3_link_put_u32(payload, nonce);
    return packet_of(CM3_LINK_SYNC, payload);
}

static const uint8_t s_zeros[CM3_LINK_PAYLOAD_MAX] = {0U};

/* ------------------------------------------------------------------------- lengths and vectors */

static void test_each_type_has_one_payload_length_and_no_other_byte_is_a_type(void)
{
    for (uint32_t t = 0U; t < TYPES; t++) {
        TEST_ASSERT_EQUAL_UINT32(s_type_payload[t], cm3_link_payload_bytes(s_types[t]));
        TEST_ASSERT_EQUAL_UINT32(s_type_wire[t], s_type_payload[t] + CM3_LINK_OVERHEAD);
    }
    for (uint32_t byte = 0U; byte <= 0xFFU; byte++) {
        bool is_type = false;

        for (uint32_t t = 0U; t < TYPES; t++) {
            is_type = is_type || (s_types[t] == (uint8_t)byte);
        }
        if (!is_type) {
            TEST_ASSERT_EQUAL_UINT32_MESSAGE(0U, cm3_link_payload_bytes((uint8_t)byte),
                                             "a byte that is no type has a payload length");
        }
    }
    TEST_ASSERT_EQUAL_UINT32(62U, CM3_LINK_WIRE_MAX);
    TEST_ASSERT_EQUAL_UINT32(60U, CM3_LINK_PACKET_MAX);
}

static void test_the_vectors_encode_to_their_wire_bytes(void)
{
    for (uint32_t v = 0U; v < VECTORS; v++) {
        uint8_t payload[CM3_LINK_PAYLOAD_MAX];
        uint8_t expected[CM3_LINK_WIRE_MAX];
        uint8_t wire[CM3_LINK_WIRE_MAX];
        const uint32_t payload_bytes = from_hex(s_vectors[v].payload, payload, sizeof(payload));
        const uint32_t wire_bytes = from_hex(s_vectors[v].wire, expected, sizeof(expected));

        TEST_ASSERT_EQUAL_UINT32_MESSAGE(
            wire_bytes, cm3_link_encode(s_vectors[v].type, payload, payload_bytes, wire),
            s_vectors[v].name);
        TEST_ASSERT_EQUAL_HEX8_ARRAY_MESSAGE(expected, wire, wire_bytes, s_vectors[v].name);
    }
}

static void test_the_vectors_decode_to_their_packets_at_the_delimiter(void)
{
    for (uint32_t v = 0U; v < VECTORS; v++) {
        uint8_t payload[CM3_LINK_PAYLOAD_MAX];
        uint8_t wire[CM3_LINK_WIRE_MAX];
        const uint32_t payload_bytes = from_hex(s_vectors[v].payload, payload, sizeof(payload));
        const uint32_t wire_bytes = from_hex(s_vectors[v].wire, wire, sizeof(wire));
        cm3_link_packet_t packet = {0};

        /* decode_one(): the delimiter, and no byte before it, ends the block. */
        TEST_ASSERT_EQUAL_INT_MESSAGE(CM3_LINK_PACKET, decode_one(wire, wire_bytes, &packet),
                                      s_vectors[v].name);
        TEST_ASSERT_EQUAL_HEX8_MESSAGE(s_vectors[v].type, packet.type, s_vectors[v].name);
        TEST_ASSERT_EQUAL_UINT32_MESSAGE(payload_bytes, packet.payload_bytes, s_vectors[v].name);
        TEST_ASSERT_EQUAL_HEX8_ARRAY_MESSAGE(payload, packet.payload, payload_bytes,
                                             s_vectors[v].name);
    }
}

static void test_every_type_has_a_vector(void)
{
    for (uint32_t t = 0U; t < TYPES; t++) {
        bool found = false;

        for (uint32_t v = 0U; v < VECTORS; v++) {
            found = found || (s_vectors[v].type == s_types[t]);
        }
        TEST_ASSERT_TRUE_MESSAGE(found, "a type without a vector");
    }
}

/* COBS's trailing-zero case: a packet whose last byte, its CRC, is 0x00 ends its block with a code
 * byte 0x01, an empty last run, before the delimiter. Only such packets catch a decoder that drops
 * the zero before an empty last run, or an encoder that leaves that code byte out, so the table
 * keeps at least one. */
static void test_the_table_has_a_packet_whose_crc_is_zero(void)
{
    uint32_t found = 0U;

    for (uint32_t v = 0U; v < VECTORS; v++) {
        uint8_t bytes[CM3_LINK_PACKET_MAX];
        uint8_t wire[CM3_LINK_WIRE_MAX];
        const uint32_t n = 1U + from_hex(s_vectors[v].payload, &bytes[1], CM3_LINK_PAYLOAD_MAX);
        const uint32_t wire_bytes = from_hex(s_vectors[v].wire, wire, sizeof(wire));

        bytes[0] = s_vectors[v].type;
        if ((crc8_j1850_update(CRC8_J1850_INIT, bytes, n) ^ CRC8_J1850_XOROUT) == 0U) {
            TEST_ASSERT_EQUAL_HEX8_MESSAGE(0x01U, wire[wire_bytes - 2U], s_vectors[v].name);
            found++;
        }
    }
    TEST_ASSERT_GREATER_OR_EQUAL_UINT32(1U, found);
}

static void test_the_frame_vectors_are_the_layouts_of_their_frames(void)
{
    for (uint32_t f = 0U; f < FRAMES; f++) {
        const vector_t *const vector = vector_named(s_frames[f].name);
        const can_frame_t *const frame = &s_frames[f].frame;
        uint8_t expected[CM3_LINK_LAYOUT_BYTES];
        uint8_t layout[CM3_LINK_LAYOUT_BYTES];
        can_frame_t back;

        TEST_ASSERT_EQUAL_UINT32(CM3_LINK_LAYOUT_BYTES,
                                 from_hex(vector->payload, expected, sizeof(expected)));
        cm3_link_frame_to_layout(frame, layout);
        TEST_ASSERT_EQUAL_HEX8_ARRAY_MESSAGE(expected, layout, CM3_LINK_LAYOUT_BYTES, vector->name);

        TEST_ASSERT_TRUE_MESSAGE(cm3_link_layout_to_frame(layout, &back), vector->name);
        TEST_ASSERT_EQUAL_HEX32(frame->id, back.id);
        TEST_ASSERT_EQUAL_HEX8(frame->flags, back.flags);
        TEST_ASSERT_EQUAL_UINT8(frame->dlc, back.dlc);
        if (((frame->flags & CAN_FLAG_RTR) == 0U) && (frame->dlc > 0U)) {
            TEST_ASSERT_EQUAL_HEX8_ARRAY(frame->data, back.data, frame->dlc);
        }
    }
}

/* ---------------------------------------------------------------------------- fixed lengths */

static void test_the_encoder_refuses_a_length_that_is_not_the_types_and_a_byte_that_is_no_type(void)
{
    static const uint8_t no_types[] = {0x00U, 0x04U, 0x10U, 0x14U, 0x21U, 0xFFU};
    uint8_t wire[CM3_LINK_WIRE_MAX];

    for (uint32_t i = 0U; i < CM3_LINK_WIRE_MAX; i++) {
        wire[i] = 0xA5U;
    }
    for (uint32_t t = 0U; t < TYPES; t++) {
        TEST_ASSERT_EQUAL_UINT32(
            0U, cm3_link_encode(s_types[t], s_zeros, s_type_payload[t] - 1U, wire));
        TEST_ASSERT_EQUAL_UINT32(
            0U, cm3_link_encode(s_types[t], s_zeros, s_type_payload[t] + 1U, wire));
    }
    for (uint32_t i = 0U; i < sizeof(no_types); i++) {
        for (uint32_t length = 0U; length <= CM3_LINK_PAYLOAD_MAX; length++) {
            TEST_ASSERT_EQUAL_UINT32(0U, cm3_link_encode(no_types[i], s_zeros, length, wire));
        }
    }
    for (uint32_t i = 0U; i < CM3_LINK_WIRE_MAX; i++) {
        TEST_ASSERT_EQUAL_HEX8_MESSAGE(0xA5U, wire[i], "a refused packet wrote to the wire");
    }
}

/* A FRAME_OUT of 21 bytes on the wire (a payload of 17), and every type one byte short or long,
 * each with a CRC that holds: bad for its length, never a packet. The longest type one byte
 * long is longer than any packet, which the decoder finds before it has the whole block. */
static void test_a_packet_one_byte_long_or_short_is_bad_for_its_length(void)
{
    for (uint32_t t = 0U; t < TYPES; t++) {
        uint8_t bytes[CM3_LINK_PACKET_MAX + 2U] = {0U};
        uint8_t wire[CM3_LINK_WIRE_MAX + 4U];
        cm3_link_packet_t packet = {0};
        const cm3_link_result_t too_long = (s_type_payload[t] == CM3_LINK_PAYLOAD_MAX)
                                               ? CM3_LINK_BAD_OVERLONG
                                               : CM3_LINK_BAD_LENGTH;
        uint32_t n;

        bytes[0] = s_types[t];
        n = wire_of(bytes, 1U + s_type_payload[t] + 1U, true, wire);
        TEST_ASSERT_EQUAL_UINT32(s_type_wire[t] + 1U, n);
        TEST_ASSERT_EQUAL_INT(too_long, decode_one(wire, n, &packet));

        n = wire_of(bytes, 1U + s_type_payload[t] - 1U, true, wire);
        TEST_ASSERT_EQUAL_INT(CM3_LINK_BAD_LENGTH, decode_one(wire, n, &packet));

        /* And the right length is a packet, so the length is what the decoder refused. */
        n = wire_of(bytes, 1U + s_type_payload[t], true, wire);
        TEST_ASSERT_EQUAL_INT(CM3_LINK_PACKET, decode_one(wire, n, &packet));
    }
}

static void test_a_byte_that_is_no_type_is_bad_with_a_crc_that_holds(void)
{
    static const uint8_t no_types[] = {0x04U, 0x10U, 0x14U, 0x21U, 0xFFU};

    for (uint32_t i = 0U; i < sizeof(no_types); i++) {
        uint8_t bytes[1U + CM3_LINK_LAYOUT_BYTES] = {0U};
        uint8_t wire[CM3_LINK_WIRE_MAX];
        cm3_link_packet_t packet = {0};

        bytes[0] = no_types[i];
        const uint32_t n = wire_of(bytes, sizeof(bytes), true, wire);

        TEST_ASSERT_EQUAL_INT(CM3_LINK_BAD_TYPE, decode_one(wire, n, &packet));
    }
}

/* ------------------------------------------------------------------------------ corrupt blocks */

/* Each bit of each vector's type and payload, flipped with the CRC left as it was: CRC-8 finds
 * every single-bit error, and the CRC is checked before the type and the length. */
static void test_every_single_bit_error_is_a_crc_error(void)
{
    for (uint32_t v = 0U; v < VECTORS; v++) {
        uint8_t bytes[CM3_LINK_PACKET_MAX];
        uint8_t wire[CM3_LINK_WIRE_MAX];
        const uint32_t payload_bytes =
            from_hex(s_vectors[v].payload, &bytes[1], CM3_LINK_PAYLOAD_MAX);
        const uint32_t n = 1U + payload_bytes;

        bytes[0] = s_vectors[v].type;
        bytes[n] = (uint8_t)(crc8_j1850_update(CRC8_J1850_INIT, bytes, n) ^ CRC8_J1850_XOROUT);
        for (uint32_t bit = 0U; bit < (8U * n); bit++) {
            cm3_link_packet_t packet = {0};

            bytes[bit / 8U] ^= (uint8_t)(1U << (bit % 8U));
            const uint32_t wire_bytes = wire_of(bytes, n + 1U, false, wire);
            TEST_ASSERT_EQUAL_INT_MESSAGE(CM3_LINK_BAD_CRC, decode_one(wire, wire_bytes, &packet),
                                          s_vectors[v].name);
            bytes[bit / 8U] ^= (uint8_t)(1U << (bit % 8U));
        }
    }
}

static void test_a_block_that_ends_inside_a_run_is_bad(void)
{
    /* ONLINE's first code byte 0x08 promises 7 bytes; the delimiter comes after 2. */
    static const uint8_t cut[] = {0x08U, 0x02U, 0x78U, 0x00U};
    cm3_link_packet_t packet = {0};

    TEST_ASSERT_EQUAL_INT(CM3_LINK_BAD_COBS, decode_one(cut, sizeof(cut), &packet));
}

static void test_an_overlong_block_is_bad_and_the_next_packet_decodes(void)
{
    uint8_t stream[STREAM_MAX];
    uint32_t n = 0U;
    cm3_link_decoder_t decoder;
    fed_t fed = {0};

    for (; n < 300U; n++) {
        stream[n] = 0x55U;
    }
    stream[n] = 0U;
    n++;
    n += wire_named("sync", &stream[n]);

    cm3_link_decoder_init(&decoder);
    feed(&decoder, stream, n, &fed);
    TEST_ASSERT_EQUAL_UINT32(2U, fed.blocks);
    TEST_ASSERT_EQUAL_INT(CM3_LINK_BAD_OVERLONG, fed.results[0]);
    TEST_ASSERT_EQUAL_INT(CM3_LINK_PACKET, fed.results[1]);
    TEST_ASSERT_EQUAL_HEX8(CM3_LINK_SYNC, fed.packets[0].type);
}

/* ------------------------------------------------------------------- resynchronisation, 0x00 */

static void test_a_lone_delimiter_is_an_empty_block_not_a_bad_one(void)
{
    uint8_t stream[STREAM_MAX] = {0U, 0U};
    uint32_t n = 2U;
    cm3_link_decoder_t decoder;
    fed_t fed = {0};

    n += wire_named("online", &stream[n]);
    cm3_link_decoder_init(&decoder);
    feed(&decoder, stream, n, &fed);
    TEST_ASSERT_EQUAL_UINT32(3U, fed.blocks);
    TEST_ASSERT_EQUAL_UINT32(2U, fed.empty);
    TEST_ASSERT_EQUAL_UINT32(0U, fed.bad);
    TEST_ASSERT_EQUAL_UINT32(1U, fed.packets_n);
    TEST_ASSERT_FALSE(cm3_link_is_bad(CM3_LINK_EMPTY));
    TEST_ASSERT_EQUAL_HEX8(CM3_LINK_ONLINE, fed.packets[0].type);
}

/* A packet cut off after `cut` bytes (a node reset in the middle of it), then two whole ones:
 * the cut bytes and the first whole packet are one bad block, and the second decodes. */
static void test_a_cut_packet_costs_the_packet_after_it_and_no_more(void)
{
    uint8_t cut_from[CM3_LINK_WIRE_MAX];
    const uint32_t cut_length = wire_named("frame_out_base", cut_from);

    for (uint32_t cut = 1U; cut < cut_length; cut++) {
        uint8_t stream[STREAM_MAX];
        uint32_t n = 0U;
        cm3_link_decoder_t decoder;
        fed_t fed = {0};

        for (; n < cut; n++) {
            stream[n] = cut_from[n];
        }
        n += wire_named("frame_out_extended", &stream[n]);
        n += wire_named("online", &stream[n]);

        cm3_link_decoder_init(&decoder);
        feed(&decoder, stream, n, &fed);
        TEST_ASSERT_EQUAL_UINT32(2U, fed.blocks);
        TEST_ASSERT_TRUE(cm3_link_is_bad(fed.results[0]));
        TEST_ASSERT_EQUAL_INT(CM3_LINK_PACKET, fed.results[1]);
        TEST_ASSERT_EQUAL_HEX8(CM3_LINK_ONLINE, fed.packets[0].type);
    }
}

/* What the node sends before its first ONLINE: a lone 0x00 ends whatever a reset cut off, so the
 * ONLINE after it is whole, wherever the cut was. (Cut before its delimiter, the packet would be
 * whole: the lone 0x00 would end it.) */
static void test_a_leading_delimiter_keeps_the_online_after_a_cut_whole(void)
{
    uint8_t cut_from[CM3_LINK_WIRE_MAX];
    const uint32_t cut_length = wire_named("sim_done", cut_from);

    for (uint32_t cut = 0U; cut < (cut_length - 1U); cut++) {
        uint8_t stream[STREAM_MAX];
        uint32_t n = 0U;
        cm3_link_decoder_t decoder;
        fed_t fed = {0};

        for (; n < cut; n++) {
            stream[n] = cut_from[n];
        }
        stream[n] = 0U;
        n++;
        n += wire_named("online", &stream[n]);

        cm3_link_decoder_init(&decoder);
        feed(&decoder, stream, n, &fed);
        TEST_ASSERT_EQUAL_UINT32(1U, fed.packets_n);
        TEST_ASSERT_EQUAL_HEX8(CM3_LINK_ONLINE, fed.packets[0].type);
        TEST_ASSERT_EQUAL_HEX32(0x12345678U, cm3_link_get_u32(fed.packets[0].payload));
        /* The cut, if anything was cut, is one bad block; nothing cut, one empty block. */
        TEST_ASSERT_EQUAL_UINT32(2U, fed.blocks);
        TEST_ASSERT_EQUAL_UINT32((cut == 0U) ? 0U : 1U, fed.bad);
    }
}

/* ----------------------------------------------------------------------------------- the layout */

static void test_the_layout_has_one_encoding_per_frame(void)
{
    uint8_t good[CM3_LINK_LAYOUT_BYTES] = {0U};
    can_frame_t frame;

    TEST_ASSERT_EQUAL_UINT32(CM3_LINK_LAYOUT_BYTES,
                             from_hex(vector_named("frame_in_uds")->payload, good, sizeof(good)));
    TEST_ASSERT_TRUE(cm3_link_layout_to_frame(good, &frame));

    /* Each change makes a layout that is no frame, and leaves `frame` as it was. */
    for (uint32_t change = 0U; change < 7U; change++) {
        uint8_t layout[CM3_LINK_LAYOUT_BYTES];
        can_frame_t untouched = {.id = 0xABCU, .flags = 0x5AU, .dlc = 0xEEU, .data = {0x77U}};

        for (uint32_t i = 0U; i < CM3_LINK_LAYOUT_BYTES; i++) {
            layout[i] = good[i];
        }
        switch (change) {
        case 0U:
            layout[3] |= 0x20U; /* the error flag */
            break;
        case 1U:
            layout[4] = 9U; /* a length above 8 */
            break;
        case 2U:
            cm3_link_put_u32(layout, 0x800U); /* a base identifier above 0x7FF */
            break;
        case 3U:
            layout[5] = 1U; /* a padding byte */
            break;
        case 4U:
            layout[7] = 0x80U; /* the last padding byte */
            break;
        case 5U:
            layout[15] = 1U; /* a byte past the length (8 -> 3 data bytes) */
            layout[4] = 3U;
            break;
        default:
            layout[3] |= 0x40U; /* a remote frame with data bytes */
            break;
        }
        TEST_ASSERT_FALSE_MESSAGE(cm3_link_layout_to_frame(layout, &untouched),
                                  "a layout that is no frame was taken");
        TEST_ASSERT_EQUAL_HEX32(0xABCU, untouched.id);
        TEST_ASSERT_EQUAL_HEX8(0x5AU, untouched.flags);
        TEST_ASSERT_EQUAL_HEX8(0xEEU, untouched.dlc);
    }

    /* An extended identifier above 0x7FF is a frame. */
    cm3_link_put_u32(good, 0x80000800U);
    TEST_ASSERT_TRUE(cm3_link_layout_to_frame(good, &frame));
    TEST_ASSERT_EQUAL_HEX32(0x800U, frame.id);
    TEST_ASSERT_EQUAL_HEX8(CAN_FLAG_EXT, frame.flags);
}

/* An identifier with bits above bit 28 set: they would land on the layout's error (29), remote
 * (30) and extended (31) flags. Only the 29 identifier bits are kept, and the flags are the
 * frame's own. */
static void test_the_layout_keeps_29_bits_of_the_identifier(void)
{
    static const struct {
        can_frame_t frame;
        uint32_t can_id;
    } cases[] = {
        {{.id = 0xFFFFFFFFU, .flags = 0U, .dlc = 1U, .data = {0x5AU}}, 0x1FFFFFFFU},
        {{.id = 0xFFFFFFFFU, .flags = CAN_FLAG_EXT, .dlc = 1U, .data = {0x5AU}}, 0x9FFFFFFFU},
        {{.id = 0xE0000123U, .flags = CAN_FLAG_RTR, .dlc = 1U, .data = {0x5AU}}, 0x40000123U},
    };

    for (uint32_t c = 0U; c < (sizeof(cases) / sizeof(cases[0])); c++) {
        uint8_t layout[CM3_LINK_LAYOUT_BYTES];

        cm3_link_frame_to_layout(&cases[c].frame, layout);
        TEST_ASSERT_EQUAL_HEX32(cases[c].can_id, cm3_link_get_u32(layout));
        TEST_ASSERT_EQUAL_UINT8(1U, layout[4]);
    }
}

/* A length code above 8: the layout says 8 and holds the 8 data bytes, and the copy of the data
 * stops at the layout's end (a length of 15 would write 7 bytes past it). A remote frame's length
 * is capped too, with no data bytes. */
static void test_the_layout_caps_the_length_at_8_and_writes_nothing_past_it(void)
{
    static const uint8_t dlcs[] = {9U, 15U, 0xFFU};

    for (uint32_t i = 0U; i < (sizeof(dlcs) / sizeof(dlcs[0])); i++) {
        for (uint32_t remote = 0U; remote < 2U; remote++) {
            /* The layout, and bytes after it that must keep their fill. */
            struct {
                uint8_t layout[CM3_LINK_LAYOUT_BYTES];
                uint8_t after[CM3_LINK_LAYOUT_BYTES];
            } out;
            const can_frame_t frame = {.id = 0x123U,
                                       .flags = (remote != 0U) ? CAN_FLAG_RTR : 0U,
                                       .dlc = dlcs[i],
                                       .data = {1U, 2U, 3U, 4U, 5U, 6U, 7U, 8U}};
            can_frame_t back;

            for (uint32_t b = 0U; b < CM3_LINK_LAYOUT_BYTES; b++) {
                out.layout[b] = 0xA5U;
                out.after[b] = 0xA5U;
            }
            cm3_link_frame_to_layout(&frame, out.layout);
            TEST_ASSERT_EQUAL_UINT8_MESSAGE(CAN_MAX_DLC, out.layout[4], "the length is not capped");
            for (uint32_t b = 0U; b < CAN_MAX_DLC; b++) {
                TEST_ASSERT_EQUAL_HEX8((remote != 0U) ? 0U : frame.data[b], out.layout[8U + b]);
            }
            for (uint32_t b = 0U; b < CM3_LINK_LAYOUT_BYTES; b++) {
                TEST_ASSERT_EQUAL_HEX8_MESSAGE(0xA5U, out.after[b], "a byte past the layout");
            }
            /* And the layout is a valid one, of the capped frame. */
            TEST_ASSERT_TRUE(cm3_link_layout_to_frame(out.layout, &back));
            TEST_ASSERT_EQUAL_UINT8(CAN_MAX_DLC, back.dlc);
        }
    }
}

/* ------------------------------------------------------------------------------- the epoch gate */

#define NONCE       0x5EED0001U
#define OLD_NONCE   0x5EED0000U
#define OTHER_NONCE 0xFFFFFFFFU

static void test_the_gate_drops_everything_before_sync_with_its_nonce(void)
{
    cm3_link_gate_t gate;
    const cm3_link_packet_t frame_in = packet_of(CM3_LINK_FRAME_IN, s_zeros);
    const cm3_link_packet_t sim = packet_of(CM3_LINK_SIM, s_zeros);
    const cm3_link_packet_t old_sync = sync_of(OLD_NONCE);
    const cm3_link_packet_t sync = sync_of(NONCE);

    cm3_link_gate_init(&gate, NONCE);
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &frame_in));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE, cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &sim));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &old_sync));
    /* A bad block before SYNC is stale too: the node may start reading inside a packet. */
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE, cm3_link_gate_admit(&gate, CM3_LINK_BAD_CRC, NULL));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE, cm3_link_gate_admit(&gate, CM3_LINK_BAD_COBS, NULL));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_NONE, cm3_link_gate_admit(&gate, CM3_LINK_EMPTY, NULL));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_NONE, cm3_link_gate_admit(&gate, CM3_LINK_MORE, NULL));

    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_OPENED, cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &sync));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_DELIVER,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &frame_in));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_DELIVER, cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &sim));
}

static void test_once_open_every_sync_is_ignored_and_a_bad_block_is_bad(void)
{
    cm3_link_gate_t gate;
    const cm3_link_packet_t sync = sync_of(NONCE);
    const cm3_link_packet_t other = sync_of(OTHER_NONCE);
    const cm3_link_packet_t frame_in = packet_of(CM3_LINK_FRAME_IN, s_zeros);

    cm3_link_gate_init(&gate, NONCE);
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_OPENED, cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &sync));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_IGNORED,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &sync));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_IGNORED,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &other));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_BAD, cm3_link_gate_admit(&gate, CM3_LINK_BAD_LENGTH, NULL));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_NONE, cm3_link_gate_admit(&gate, CM3_LINK_EMPTY, NULL));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_DELIVER,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &frame_in));
}

/* A packet of the node's own direction coming back is an echo: bad, open or not. */
static void test_the_nodes_own_packets_are_bad_on_either_side_of_sync(void)
{
    static const uint8_t own[] = {CM3_LINK_FRAME_OUT, CM3_LINK_ONLINE, CM3_LINK_SIM_DONE};
    const cm3_link_packet_t sync = sync_of(NONCE);
    cm3_link_gate_t gate;

    cm3_link_gate_init(&gate, NONCE);
    for (uint32_t i = 0U; i < sizeof(own); i++) {
        const cm3_link_packet_t packet = packet_of(own[i], s_zeros);

        TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_BAD,
                              cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &packet));
    }
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_OPENED, cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &sync));
    for (uint32_t i = 0U; i < sizeof(own); i++) {
        const cm3_link_packet_t packet = packet_of(own[i], s_zeros);

        TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_BAD,
                              cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &packet));
    }
}

/* What the node reads after a reset, through the decoder and the gate: the end of a FRAME_IN the
 * host wrote before the reset, two more, the previous start's SYNC, this start's SYNC and one
 * live FRAME_IN. Only the live one is delivered. */
static void test_a_stale_frame_in_before_sync_is_never_delivered(void)
{
    uint8_t stream[STREAM_MAX];
    uint8_t wire[CM3_LINK_WIRE_MAX];
    uint8_t layout[CM3_LINK_LAYOUT_BYTES];
    const can_frame_t stale = {.id = 0x7E0U, .dlc = 8U, .data = {0x02U, 0x10U, 0x03U}};
    const can_frame_t live = {.id = 0x6F0U, .dlc = 3U, .data = {0x01U, 0x02U, 0x03U}};
    uint32_t n = 0U;
    uint32_t length;
    cm3_link_decoder_t decoder;
    cm3_link_gate_t gate;
    uint32_t counts[CM3_LINK_GATE_BAD + 1] = {0U};
    can_frame_t delivered = {0};

    cm3_link_frame_to_layout(&stale, layout);
    length = cm3_link_encode(CM3_LINK_FRAME_IN, layout, CM3_LINK_LAYOUT_BYTES, wire);
    for (uint32_t i = 7U; i < length; i++) { /* the end of one, cut by the reset */
        stream[n] = wire[i];
        n++;
    }
    for (uint32_t copy = 0U; copy < 2U; copy++) {
        for (uint32_t i = 0U; i < length; i++) {
            stream[n] = wire[i];
            n++;
        }
    }
    cm3_link_put_u32(layout, OLD_NONCE);
    n += cm3_link_encode(CM3_LINK_SYNC, layout, CM3_LINK_SYNC_BYTES, &stream[n]);
    cm3_link_put_u32(layout, NONCE);
    n += cm3_link_encode(CM3_LINK_SYNC, layout, CM3_LINK_SYNC_BYTES, &stream[n]);
    cm3_link_frame_to_layout(&live, layout);
    n += cm3_link_encode(CM3_LINK_FRAME_IN, layout, CM3_LINK_LAYOUT_BYTES, &stream[n]);

    cm3_link_decoder_init(&decoder);
    cm3_link_gate_init(&gate, NONCE);
    for (uint32_t i = 0U; i < n; i++) {
        cm3_link_packet_t packet = {0};
        const cm3_link_result_t result = cm3_link_decoder_push(&decoder, stream[i], &packet);
        const cm3_link_verdict_t verdict = cm3_link_gate_admit(&gate, result, &packet);

        counts[verdict]++;
        if (verdict == CM3_LINK_GATE_DELIVER) {
            TEST_ASSERT_EQUAL_HEX8(CM3_LINK_FRAME_IN, packet.type);
            TEST_ASSERT_TRUE(cm3_link_layout_to_frame(packet.payload, &delivered));
            TEST_ASSERT_EQUAL_HEX32_MESSAGE(live.id, delivered.id,
                                            "a stale FRAME_IN before SYNC is delivered");
        }
    }
    /* The cut end, the two stale frames and the old SYNC. */
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(4U, counts[CM3_LINK_GATE_STALE], "stale blocks");
    TEST_ASSERT_EQUAL_UINT32(1U, counts[CM3_LINK_GATE_OPENED]);
    TEST_ASSERT_EQUAL_UINT32_MESSAGE(1U, counts[CM3_LINK_GATE_DELIVER], "delivered frames");
    TEST_ASSERT_EQUAL_UINT32(0U, counts[CM3_LINK_GATE_BAD]);
    TEST_ASSERT_EQUAL_UINT32(0U, counts[CM3_LINK_GATE_IGNORED]);
}

static void test_a_new_start_closes_the_gate_again(void)
{
    cm3_link_gate_t gate;
    const cm3_link_packet_t first = sync_of(OLD_NONCE);
    const cm3_link_packet_t second = sync_of(NONCE);
    const cm3_link_packet_t frame_in = packet_of(CM3_LINK_FRAME_IN, s_zeros);

    cm3_link_gate_init(&gate, OLD_NONCE);
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_OPENED,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &first));
    cm3_link_gate_init(&gate, NONCE);
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE, cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &first));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_STALE,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &frame_in));
    TEST_ASSERT_EQUAL_INT(CM3_LINK_GATE_OPENED,
                          cm3_link_gate_admit(&gate, CM3_LINK_PACKET, &second));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_each_type_has_one_payload_length_and_no_other_byte_is_a_type);
    RUN_TEST(test_the_vectors_encode_to_their_wire_bytes);
    RUN_TEST(test_the_vectors_decode_to_their_packets_at_the_delimiter);
    RUN_TEST(test_every_type_has_a_vector);
    RUN_TEST(test_the_table_has_a_packet_whose_crc_is_zero);
    RUN_TEST(test_the_frame_vectors_are_the_layouts_of_their_frames);
    RUN_TEST(test_the_encoder_refuses_a_length_that_is_not_the_types_and_a_byte_that_is_no_type);
    RUN_TEST(test_a_packet_one_byte_long_or_short_is_bad_for_its_length);
    RUN_TEST(test_a_byte_that_is_no_type_is_bad_with_a_crc_that_holds);
    RUN_TEST(test_every_single_bit_error_is_a_crc_error);
    RUN_TEST(test_a_block_that_ends_inside_a_run_is_bad);
    RUN_TEST(test_an_overlong_block_is_bad_and_the_next_packet_decodes);
    RUN_TEST(test_a_lone_delimiter_is_an_empty_block_not_a_bad_one);
    RUN_TEST(test_a_cut_packet_costs_the_packet_after_it_and_no_more);
    RUN_TEST(test_a_leading_delimiter_keeps_the_online_after_a_cut_whole);
    RUN_TEST(test_the_layout_has_one_encoding_per_frame);
    RUN_TEST(test_the_layout_keeps_29_bits_of_the_identifier);
    RUN_TEST(test_the_layout_caps_the_length_at_8_and_writes_nothing_past_it);
    RUN_TEST(test_the_gate_drops_everything_before_sync_with_its_nonce);
    RUN_TEST(test_once_open_every_sync_is_ignored_and_a_bad_block_is_bad);
    RUN_TEST(test_the_nodes_own_packets_are_bad_on_either_side_of_sync);
    RUN_TEST(test_a_stale_frame_in_before_sync_is_never_delivered);
    RUN_TEST(test_a_new_start_closes_the_gate_again);
    return UNITY_END();
}
