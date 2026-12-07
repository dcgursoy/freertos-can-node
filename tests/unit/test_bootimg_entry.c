/* SPDX-License-Identifier: MIT */
/*
 * lib/bootimg's entry checks (bootimg_entry.h): every refusal of the vector table and of the
 * jump check, each on an image that passes everything else, so that a test fails if its check
 * is removed. The device is a RAM flash with the AN385's layout numbers in small: a slot of
 * 32 KiB at device address 0x2000, mapped at the AN385's CPU base.
 */
#include <string.h>

#include "bootimg/bootimg.h"
#include "bootimg/bootimg_entry.h"
#include "image/image.h"
#include "unity.h"

#define RAM_SIZE     (64U * 1024U)
#define SLOT_ADDR    0x2000U
#define SLOT_SIZE    (32U * 1024U)
#define CPU_BASE     0x21000000U
#define RAM_START    0x20000000U
#define STACK_LIMIT  0x2001FF00U
#define TABLE        (CPU_BASE + SLOT_ADDR + IMAGE_PAYLOAD_OFFSET)
#define PAYLOAD_SIZE 4096U
#define VERSION      0x01020003U

typedef struct {
    uint8_t mem[RAM_SIZE];
    uint32_t fail_at; /* a read that covers this address fails; UINT32_MAX: none */
} ram_t;

static ram_t s_ram;
static flash_dev_t s_dev;
static const bootimg_entry_map_t MAP = {
    .cpu_base = CPU_BASE, .ram_start = RAM_START, .stack_limit = STACK_LIMIT};
static uint32_t s_words[BOOTIMG_ENTRY_TABLE_WORDS];
static uint8_t s_id[BOOT_IMAGE_ID_SIZE];

static flash_status_t ram_read(void *ctx, uint32_t addr, uint8_t *dst, uint32_t len)
{
    const ram_t *ram = ctx;
    flash_status_t status = FLASH_E_RANGE;

    if ((len != 0U) && (addr < RAM_SIZE) && (len <= (RAM_SIZE - addr))) {
        if ((ram->fail_at >= addr) && (ram->fail_at < (addr + len))) {
            status = FLASH_E_POWER_LOST;
        } else {
            (void)memcpy(dst, &ram->mem[addr], len);
            status = FLASH_OK;
        }
    }

    return status;
}

/* A table that passes every check: stack at the limit, every handler in the code, one
 * interrupt without a handler (0). */
static void good_words(uint32_t words[BOOTIMG_ENTRY_TABLE_WORDS])
{
    words[0] = STACK_LIMIT;
    for (uint32_t i = 1U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
        words[i] = (TABLE + BOOTIMG_ENTRY_TABLE_SIZE + (4U * i)) | 1U;
    }
    words[7] = 0U;
}

/* Write `words` as the slot's table, and a payload of `payload_size` bytes with it, under a
 * header for `target`; the id of that header into s_id. */
static void put_image(const uint32_t words[BOOTIMG_ENTRY_TABLE_WORDS], uint32_t payload_size,
                      uint32_t target)
{
    uint8_t *payload = &s_ram.mem[SLOT_ADDR + IMAGE_PAYLOAD_OFFSET];
    uint8_t digest[SHA256_DIGEST_SIZE];
    image_header_t header;

    for (uint32_t i = 0U; i < payload_size; i++) {
        payload[i] = (uint8_t)(i * 7U);
    }
    for (uint32_t i = 0U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
        for (uint32_t b = 0U; b < 4U; b++) {
            payload[(4U * i) + b] = (uint8_t)(words[i] >> (8U * b));
        }
    }
    TEST_ASSERT_TRUE(sha256_compute(payload, payload_size, digest));
    TEST_ASSERT_TRUE(image_header_init(&header, target, VERSION, payload_size, digest));
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_ram.mem[SLOT_ADDR]));
    TEST_ASSERT_TRUE(bootimg_image_id(&header, s_id));
}

static bootimg_entry_jump_t jump_input(void)
{
    const bootimg_entry_jump_t in = {.dev = &s_dev,
                                     .slot_addr = SLOT_ADDR,
                                     .slot_size = SLOT_SIZE,
                                     .target = IMAGE_TARGET_MPS2_AN385,
                                     .version = VERSION,
                                     .validated_id = s_id,
                                     .written_outside_meta = false};
    return in;
}

static bootimg_entry_status_t table_check_at(uint32_t table)
{
    return bootimg_entry_check_table(s_words, table, PAYLOAD_SIZE, &MAP, NULL);
}

static bootimg_entry_status_t table_check(void)
{
    return table_check_at(TABLE);
}

void setUp(void)
{
    (void)memset(s_ram.mem, 0xFF, sizeof(s_ram.mem));
    s_ram.fail_at = UINT32_MAX;
    (void)memset(&s_dev, 0, sizeof(s_dev));
    s_dev.geometry = (flash_geometry_t){
        .size = RAM_SIZE, .sector_size = 4096U, .page_size = 256U, .unit_size = 8U};
    s_dev.ctx = &s_ram;
    s_dev.read = ram_read;
    good_words(s_words);
}

void tearDown(void)
{
}

/* ------------------------------------------------------------------------- the vector table */

static void test_a_good_table_passes_and_is_reported(void)
{
    bootimg_entry_t out;

    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK,
                      bootimg_entry_check_table(s_words, TABLE, PAYLOAD_SIZE, &MAP, &out));
    TEST_ASSERT_EQUAL_HEX32(TABLE, out.table);
    TEST_ASSERT_EQUAL_HEX32(STACK_LIMIT, out.stack);
    TEST_ASSERT_EQUAL_HEX32(s_words[1], out.reset);
    TEST_ASSERT_EQUAL_UINT32(PAYLOAD_SIZE, out.payload_size);
}

static void test_a_table_aligned_to_128_but_not_256_is_refused(void)
{
    good_words(s_words);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_TABLE_ALIGN,
                      bootimg_entry_check_table(s_words, TABLE + 128U, PAYLOAD_SIZE, &MAP, NULL));
}

static void test_a_payload_no_larger_than_the_table_is_refused(void)
{
    TEST_ASSERT_EQUAL(
        BOOTIMG_ENTRY_E_PAYLOAD_SIZE,
        bootimg_entry_check_table(s_words, TABLE, BOOTIMG_ENTRY_TABLE_SIZE, &MAP, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_PAYLOAD_SIZE,
                      bootimg_entry_check_table(s_words, TABLE, 0U, &MAP, NULL));
}

static void test_the_stack_pointer_has_to_be_8_aligned_in_ram_and_below_the_cell(void)
{
    static const uint32_t bad[] = {
        STACK_LIMIT - 4U, STACK_LIMIT + 8U, RAM_START, RAM_START - 8U, 0U, 0x21002000U};

    for (size_t i = 0U; i < (sizeof(bad) / sizeof(bad[0])); i++) {
        s_words[0] = bad[i];
        TEST_ASSERT_EQUAL_MESSAGE(BOOTIMG_ENTRY_E_STACK, table_check(), "a bad stack pointer");
    }
    s_words[0] = RAM_START + 8U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, table_check());
}

static void test_the_reset_handler_has_to_be_thumb_code_after_the_table(void)
{
    const uint32_t code = TABLE + BOOTIMG_ENTRY_TABLE_SIZE;
    const uint32_t bad[] = {
        code,                        /* the Thumb bit cleared */
        (TABLE + 4U) | 1U,           /* inside the table */
        (TABLE + PAYLOAD_SIZE) | 1U, /* just after the payload */
        (code + 0x100000U) | 1U,     /* the same code linked for the other slot */
        (code - 0x100000U) | 1U,     /* and the other way round */
        0U,                          /* none */
        0xFFFFFFFFU,                 /* erased */
    };

    for (size_t i = 0U; i < (sizeof(bad) / sizeof(bad[0])); i++) {
        s_words[1] = bad[i];
        TEST_ASSERT_EQUAL_MESSAGE(BOOTIMG_ENTRY_E_RESET, table_check(), "a bad reset handler");
    }
    s_words[1] = (TABLE + PAYLOAD_SIZE - 2U) | 1U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, table_check());
    s_words[1] = code | 1U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, table_check());
}

static void test_an_image_without_an_nmi_or_hardfault_handler_is_refused(void)
{
    s_words[2] = 0U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_HANDLER, table_check());
    good_words(s_words);
    s_words[3] = 0U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_HANDLER, table_check());
}

static void test_every_other_vector_is_zero_or_a_handler_in_the_code(void)
{
    for (uint32_t i = 2U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
        good_words(s_words);
        s_words[i] = (TABLE + BOOTIMG_ENTRY_TABLE_SIZE) & ~1U; /* even */
        TEST_ASSERT_EQUAL_MESSAGE(BOOTIMG_ENTRY_E_VECTOR, table_check(), "an even vector");
        s_words[i] = (TABLE + PAYLOAD_SIZE + 0x40U) | 1U; /* outside */
        TEST_ASSERT_EQUAL_MESSAGE(BOOTIMG_ENTRY_E_VECTOR, table_check(), "a vector outside");
        if (i > 3U) {
            s_words[i] = 0U;
            TEST_ASSERT_EQUAL_MESSAGE(BOOTIMG_ENTRY_OK, table_check(), "a vector of 0");
        }
    }
}

static void test_a_table_near_the_top_of_the_address_space_does_not_wrap(void)
{
    const uint32_t table = 0xFFFFFF00U;

    for (uint32_t i = 1U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
        s_words[i] = 0x00000101U; /* below the table: an end that wrapped would accept it */
    }
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_RESET,
                      bootimg_entry_check_table(s_words, table, 0x1000U, &MAP, NULL));
}

static void test_the_table_check_refuses_null_arguments(void)
{
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_table(NULL, TABLE, PAYLOAD_SIZE, &MAP, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_table(s_words, TABLE, PAYLOAD_SIZE, NULL, NULL));
}

/* ----------------------------------------------------------------- the table read from a slot */

static void test_the_slot_check_reads_the_table_little_endian(void)
{
    bootimg_entry_t out;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK,
                      bootimg_entry_check_slot(&s_dev, SLOT_ADDR, PAYLOAD_SIZE, &MAP, &out));
    TEST_ASSERT_EQUAL_HEX32(TABLE, out.table);
    TEST_ASSERT_EQUAL_HEX32(s_words[0], out.stack);
    TEST_ASSERT_EQUAL_HEX32(s_words[1], out.reset);

    s_words[1] &= ~1U;
    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_RESET,
                      bootimg_entry_check_slot(&s_dev, SLOT_ADDR, PAYLOAD_SIZE, &MAP, NULL));
}

static void test_the_slot_check_reports_a_failed_read_and_bad_arguments(void)
{
    flash_dev_t no_read;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    s_ram.fail_at = SLOT_ADDR + IMAGE_PAYLOAD_OFFSET + 100U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_FLASH,
                      bootimg_entry_check_slot(&s_dev, SLOT_ADDR, PAYLOAD_SIZE, &MAP, NULL));
    s_ram.fail_at = UINT32_MAX;
    /* A device without a read function, the image on it otherwise good: refused, not called. */
    no_read = s_dev;
    no_read.read = NULL;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_slot(&no_read, SLOT_ADDR, PAYLOAD_SIZE, &MAP, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_slot(NULL, SLOT_ADDR, PAYLOAD_SIZE, &MAP, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_slot(&s_dev, SLOT_ADDR, PAYLOAD_SIZE, NULL, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_slot(&s_dev, RAM_SIZE - 256U, PAYLOAD_SIZE, &MAP, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      bootimg_entry_check_slot(&s_dev, UINT32_MAX - 16U, PAYLOAD_SIZE, &MAP, NULL));
}

/* The table's CPU address, map->cpu_base + slot address + 256, has to fit in 32 bits. These
 * bases put it at 2^32 and at 2^32 + 256, so that it wraps to 0 and to 0x100; the table is
 * linked for the wrapped address, so it passes checks 1 to 6 and only the guard against the
 * wrap can refuse it. The largest base that does not wrap, 0xFFFFDEFF, gets past the guard. */
static void test_the_slot_check_refuses_a_cpu_base_that_wraps(void)
{
    static const uint32_t bases[] = {0xFFFFDF00U, 0xFFFFE000U};
    bootimg_entry_map_t map = MAP;

    for (size_t k = 0U; k < (sizeof(bases) / sizeof(bases[0])); k++) {
        const uint32_t table = bases[k] + SLOT_ADDR + IMAGE_PAYLOAD_OFFSET; /* wraps on purpose */

        s_words[0] = STACK_LIMIT;
        for (uint32_t i = 1U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
            s_words[i] = (table + BOOTIMG_ENTRY_TABLE_SIZE + (4U * i)) | 1U;
        }
        TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, table_check_at(table));
        put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
        map.cpu_base = bases[k];
        TEST_ASSERT_EQUAL_MESSAGE(
            BOOTIMG_ENTRY_E_ARG,
            bootimg_entry_check_slot(&s_dev, SLOT_ADDR, PAYLOAD_SIZE, &map, NULL),
            "a table address that wraps");
    }

    /* 0xFFFFDEFF puts the table at 0xFFFFFFFF: the guard lets it through, and check 1, which
     * comes before any word of the table is looked at, refuses it. */
    map.cpu_base = 0xFFFFDEFFU;
    TEST_ASSERT_EQUAL_MESSAGE(BOOTIMG_ENTRY_E_TABLE_ALIGN,
                              bootimg_entry_check_slot(&s_dev, SLOT_ADDR, PAYLOAD_SIZE, &map, NULL),
                              "the largest base that does not wrap");
}

/* ------------------------------------------------------------------------------ the jump check */

static void test_the_jump_check_passes_the_validated_image(void)
{
    bootimg_entry_jump_t in;
    bootimg_entry_t out;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, bootimg_entry_check_jump(&in, &MAP, &out));
    TEST_ASSERT_EQUAL_HEX32(TABLE, out.table);
    TEST_ASSERT_EQUAL_HEX32(STACK_LIMIT, out.stack);
    TEST_ASSERT_EQUAL_HEX32(s_words[1], out.reset);
    TEST_ASSERT_EQUAL_UINT32(PAYLOAD_SIZE, out.payload_size);
}

/* a: the header is read again and has to decode. */
static void test_a_header_that_no_longer_decodes_is_refused(void)
{
    bootimg_entry_jump_t in;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    s_ram.mem[SLOT_ADDR + 100U] ^= 0x01U; /* an unused byte: the CRC no longer matches */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_HEADER, bootimg_entry_check_jump(&in, &MAP, NULL));
    (void)memset(&s_ram.mem[SLOT_ADDR], 0xFF, IMAGE_HEADER_SIZE); /* erased */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_HEADER, bootimg_entry_check_jump(&in, &MAP, NULL));
}

static void test_a_header_that_cannot_be_read_is_refused(void)
{
    bootimg_entry_jump_t in;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    s_ram.fail_at = SLOT_ADDR + 8U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_FLASH, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* b: the target. The header is valid (its CRC right), so only this check can refuse it. */
static void test_an_image_for_another_target_is_refused(void)
{
    bootimg_entry_jump_t in;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_HOST);
    in = jump_input();
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_TARGET, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* b: the payload size, 0 or beyond the slot, in a header that is otherwise valid. */
static void test_a_payload_size_outside_the_slot_is_refused(void)
{
    bootimg_entry_jump_t in;
    image_header_t header;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    TEST_ASSERT_EQUAL(IMAGE_OK, image_header_decode(&s_ram.mem[SLOT_ADDR], &header));
    header.payload_size = SLOT_SIZE - IMAGE_HEADER_SIZE + 1U;
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_ram.mem[SLOT_ADDR]));
    in = jump_input();
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_SIZE, bootimg_entry_check_jump(&in, &MAP, NULL));
    header.payload_size = 0U;
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_ram.mem[SLOT_ADDR]));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_SIZE, bootimg_entry_check_jump(&in, &MAP, NULL));
    /* the largest size is accepted by this check (the table check follows and passes) */
    header.payload_size = SLOT_SIZE - IMAGE_HEADER_SIZE;
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_ram.mem[SLOT_ADDR]));
    TEST_ASSERT_TRUE(bootimg_image_id(&header, s_id));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* b: the version select reported. */
static void test_an_image_of_another_version_than_selected_is_refused(void)
{
    bootimg_entry_jump_t in;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    in.version = VERSION + 1U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_VERSION, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* c: a valid header of the same target, size and version, but another image (another digest):
 * only the id tells it from the validated one. */
static void test_another_image_than_the_validated_one_is_refused(void)
{
    bootimg_entry_jump_t in;
    image_header_t header;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    TEST_ASSERT_EQUAL(IMAGE_OK, image_header_decode(&s_ram.mem[SLOT_ADDR], &header));
    header.payload_sha256[0] ^= 0x80U;
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_ram.mem[SLOT_ADDR]));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ID, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* d: the table read again; here it changed after the validation (the header and id did not,
 * since the digest is not computed again). */
static void test_a_table_that_changed_after_the_validation_is_refused(void)
{
    bootimg_entry_jump_t in;
    uint8_t *reset = &s_ram.mem[SLOT_ADDR + IMAGE_PAYLOAD_OFFSET + 4U];

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    reset[0] &= (uint8_t)~1U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_RESET, bootimg_entry_check_jump(&in, &MAP, NULL));
    reset[0] |= 1U;
    s_ram.mem[SLOT_ADDR + IMAGE_PAYLOAD_OFFSET] = 0x04U; /* the stack pointer, 4-aligned */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_STACK, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* e: the guard saw a write outside the metadata. */
static void test_a_flash_written_outside_the_metadata_is_refused(void)
{
    bootimg_entry_jump_t in;

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    in.written_outside_meta = true;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_WRITTEN, bootimg_entry_check_jump(&in, &MAP, NULL));
}

/* e is the last check: when the guard saw a write and an earlier check fails as well, the result
 * is the earlier one, so that the bootloader's log names the first check that failed. */
static void test_the_write_guard_is_the_last_check_of_the_jump(void)
{
    bootimg_entry_jump_t in;
    image_header_t header;
    uint8_t *reset = &s_ram.mem[SLOT_ADDR + IMAGE_PAYLOAD_OFFSET + 4U];

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    in.written_outside_meta = true;

    s_ram.fail_at = SLOT_ADDR + 8U; /* a */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_FLASH, bootimg_entry_check_jump(&in, &MAP, NULL));
    s_ram.fail_at = UINT32_MAX;
    s_ram.mem[SLOT_ADDR + 100U] ^= 0x01U; /* a */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_HEADER, bootimg_entry_check_jump(&in, &MAP, NULL));
    s_ram.mem[SLOT_ADDR + 100U] ^= 0x01U;
    in.version = VERSION + 1U; /* b */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_VERSION, bootimg_entry_check_jump(&in, &MAP, NULL));
    in.version = VERSION;
    reset[0] &= (uint8_t)~1U; /* d */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_RESET, bootimg_entry_check_jump(&in, &MAP, NULL));
    reset[0] |= 1U;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_WRITTEN, bootimg_entry_check_jump(&in, &MAP, NULL));

    TEST_ASSERT_EQUAL(IMAGE_OK, image_header_decode(&s_ram.mem[SLOT_ADDR], &header));
    header.payload_sha256[0] ^= 0x80U; /* c */
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_ram.mem[SLOT_ADDR]));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ID, bootimg_entry_check_jump(&in, &MAP, NULL));

    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_HOST); /* b */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_TARGET, bootimg_entry_check_jump(&in, &MAP, NULL));
}

static void test_the_jump_check_refuses_bad_arguments(void)
{
    bootimg_entry_jump_t in;
    flash_dev_t no_read = s_dev;

    no_read.read = NULL;
    put_image(s_words, PAYLOAD_SIZE, IMAGE_TARGET_MPS2_AN385);
    in = jump_input();
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(NULL, &MAP, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(&in, NULL, NULL));
    in.dev = NULL;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(&in, &MAP, NULL));
    in.dev = &no_read; /* the image is good: only the missing read function can refuse it */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(&in, &MAP, NULL));
    in = jump_input();
    in.validated_id = NULL;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(&in, &MAP, NULL));
    in = jump_input();
    in.slot_size = IMAGE_HEADER_SIZE + BOOTIMG_ENTRY_TABLE_SIZE;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(&in, &MAP, NULL));
    in = jump_input();
    in.slot_addr = RAM_SIZE - 4096U; /* the slot runs past the device */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, bootimg_entry_check_jump(&in, &MAP, NULL));
}

static void test_every_status_has_a_name(void)
{
    TEST_ASSERT_EQUAL_STRING("ok", bootimg_entry_status_name(BOOTIMG_ENTRY_OK));
    TEST_ASSERT_EQUAL_STRING("reset", bootimg_entry_status_name(BOOTIMG_ENTRY_E_RESET));
    TEST_ASSERT_EQUAL_STRING("written", bootimg_entry_status_name(BOOTIMG_ENTRY_E_WRITTEN));
    const int past_last = (int)BOOTIMG_ENTRY_E_WRITTEN + 1;
    /* NOLINTNEXTLINE(clang-analyzer-optin.core.EnumCastOutOfRange): outside it on purpose */
    const bootimg_entry_status_t unknown = (bootimg_entry_status_t)past_last;

    TEST_ASSERT_EQUAL_STRING("unknown", bootimg_entry_status_name(unknown));
    for (int s = (int)BOOTIMG_ENTRY_OK; s <= (int)BOOTIMG_ENTRY_E_WRITTEN; s++) {
        TEST_ASSERT_NOT_EQUAL(
            0, strcmp("unknown", bootimg_entry_status_name((bootimg_entry_status_t)s)));
    }
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_a_good_table_passes_and_is_reported);
    RUN_TEST(test_a_table_aligned_to_128_but_not_256_is_refused);
    RUN_TEST(test_a_payload_no_larger_than_the_table_is_refused);
    RUN_TEST(test_the_stack_pointer_has_to_be_8_aligned_in_ram_and_below_the_cell);
    RUN_TEST(test_the_reset_handler_has_to_be_thumb_code_after_the_table);
    RUN_TEST(test_an_image_without_an_nmi_or_hardfault_handler_is_refused);
    RUN_TEST(test_every_other_vector_is_zero_or_a_handler_in_the_code);
    RUN_TEST(test_a_table_near_the_top_of_the_address_space_does_not_wrap);
    RUN_TEST(test_the_table_check_refuses_null_arguments);
    RUN_TEST(test_the_slot_check_reads_the_table_little_endian);
    RUN_TEST(test_the_slot_check_reports_a_failed_read_and_bad_arguments);
    RUN_TEST(test_the_slot_check_refuses_a_cpu_base_that_wraps);
    RUN_TEST(test_the_jump_check_passes_the_validated_image);
    RUN_TEST(test_a_header_that_no_longer_decodes_is_refused);
    RUN_TEST(test_a_header_that_cannot_be_read_is_refused);
    RUN_TEST(test_an_image_for_another_target_is_refused);
    RUN_TEST(test_a_payload_size_outside_the_slot_is_refused);
    RUN_TEST(test_an_image_of_another_version_than_selected_is_refused);
    RUN_TEST(test_another_image_than_the_validated_one_is_refused);
    RUN_TEST(test_a_table_that_changed_after_the_validation_is_refused);
    RUN_TEST(test_a_flash_written_outside_the_metadata_is_refused);
    RUN_TEST(test_the_write_guard_is_the_last_check_of_the_jump);
    RUN_TEST(test_the_jump_check_refuses_bad_arguments);
    RUN_TEST(test_every_status_has_a_name);
    return UNITY_END();
}
