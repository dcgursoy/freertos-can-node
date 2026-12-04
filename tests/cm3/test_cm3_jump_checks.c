/* SPDX-License-Identifier: MIT */
/*
 * The bootloader's checks before the jump (a to e of bootimg_entry.h, step 7 of docs/target.md's
 * Boot and jump) in QEMU, on the path boot_main_cm3.c takes: the NOR model over the AN385's PSRAM
 * (cm3_flash_open()), the write guard over the metadata, lib/boot's select with cm3_validator
 * behind it, then cm3_validator_check_jump(), the function the bootloader calls. Each test
 * changes the slot (or writes through the guard) AFTER select validated it, the way only a stray
 * store or a write could, and expects the check that catches that change; each change passes
 * every check before the one it targets, so a test fails if its check is removed:
 *
 *   a  the header no longer decodes                                       BOOTIMG_ENTRY_E_HEADER
 *   b  a header with a valid CRC for another target, of another version, or with a payload
 *      size beyond the slot                    BOOTIMG_ENTRY_E_TARGET, _E_VERSION, _E_SIZE
 *   c  a header of the same target, version and size for another payload  BOOTIMG_ENTRY_E_ID
 *   d  the vector table changed: the stack, the reset handler, a vector
 *                                          BOOTIMG_ENTRY_E_STACK, _E_RESET, _E_VECTOR
 *   e  a program refused by the guard                                    BOOTIMG_ENTRY_E_WRITTEN
 *
 * and the vector checks of select (step 5) on the same device: an image whose table fails is
 * never selected. The image is made here, in the PSRAM: a table for slot A whose handlers lie in
 * its payload, behind a header of lib/image (the factory's programming, past the guard).
 */
#include <stdint.h>
#include <string.h>

#include "boot/boot.h"
#include "boot_common.h"
#include "bootimg/bootimg.h"
#include "bootimg/bootimg_entry.h"
#include "cm3_flash.h"
#include "cm3_validator.h"
#include "flash_table.h"
#include "image/image.h"
#include "plat_flash.h"
#include "sha256/sha256.h"
#include "unity.h"

#define SLOT         FLASH_TABLE_SLOT_A
#define TABLE        (CM3_FLASH_CPU_BASE + SLOT + IMAGE_PAYLOAD_OFFSET)
#define CODE         (TABLE + BOOTIMG_ENTRY_TABLE_SIZE)
#define PAYLOAD_SIZE 2048U
#define STACK        0x2001FF00U
#define VERSION      0x01000000U /* 1.0.0 */

static boot_t s_boot;
static cm3_validator_t s_validator;
static cm3_flash_guard_t s_guard;
static boot_validator_t s_inner_validator;
static const flash_dev_t *s_dev; /* the guarded device, as the bootloader's select uses it */
static boot_selection_t s_sel;
static uint8_t s_digest[SHA256_DIGEST_SIZE];

static uint8_t *psram(uint32_t addr)
{
    /* The PSRAM: a fixed address, which only a conversion of the integer reaches. */
    /* NOLINTNEXTLINE(performance-no-int-to-ptr) */
    return (uint8_t *)(uintptr_t)(CM3_FLASH_CPU_BASE + addr);
}

static void no_wait(uint32_t ns)
{
    (void)ns;
}

static void put_word(uint32_t index, uint32_t word)
{
    uint8_t *const at = psram(SLOT + IMAGE_PAYLOAD_OFFSET + (4U * index));

    for (uint32_t b = 0U; b < 4U; b++) {
        at[b] = (uint8_t)(word >> (8U * b));
    }
}

/* A header for the payload in the slot, with these fields, written over the slot's header. */
static void put_header(uint32_t target, uint32_t version, uint32_t payload_size,
                       const uint8_t digest[SHA256_DIGEST_SIZE])
{
    image_header_t header;

    TEST_ASSERT_TRUE(image_header_init(&header, target, version, payload_size, digest));
    TEST_ASSERT_TRUE(image_header_encode(&header, psram(SLOT)));
}

/* The digest of the payload in the slot as it is now, and a good header for it. */
static void seal(void)
{
    TEST_ASSERT_TRUE(sha256_compute(psram(SLOT + IMAGE_PAYLOAD_OFFSET), PAYLOAD_SIZE, s_digest));
    put_header(IMAGE_TARGET_MPS2_AN385, VERSION, PAYLOAD_SIZE, s_digest);
}

/* A good image for slot A: stack at the cell, every handler in its code, one interrupt 0. */
static void put_image(void)
{
    uint8_t *const payload = psram(SLOT + IMAGE_PAYLOAD_OFFSET);

    for (uint32_t i = 0U; i < PAYLOAD_SIZE; i++) {
        payload[i] = (uint8_t)(i * 13U);
    }
    put_word(0U, STACK);
    for (uint32_t i = 1U; i < BOOTIMG_ENTRY_TABLE_WORDS; i++) {
        put_word(i, (CODE + (8U * i)) | 1U);
    }
    put_word(20U, 0U);
    seal();
}

/* The bootloader's steps 4 and 5 on an erased flash with the image in slot A: the factory state,
 * which select adopts. */
void setUp(void)
{
    const plat_flash_layout_t *const layout = plat_flash_layout();
    boot_config_t config;

    (void)memset(psram(0U), 0xFF, FLASH_TABLE_SIZE);
    put_image();
    TEST_ASSERT_TRUE(cm3_flash_open(no_wait));
    s_dev = cm3_flash_guard_init(&s_guard, plat_flash_device(), layout->meta);
    TEST_ASSERT_NOT_NULL(s_dev);
    TEST_ASSERT_TRUE(
        cm3_validator_init(&s_validator, layout, cm3_flash_entry_map(), &s_inner_validator));
    boot_common_config(&config, layout, s_dev, &s_inner_validator);
    TEST_ASSERT_EQUAL(BOOT_OK, boot_init(&s_boot, &config));
    (void)memset(&s_sel, 0, sizeof(s_sel));
}

void tearDown(void)
{
}

static void select_slot_a(void)
{
    TEST_ASSERT_EQUAL(BOOT_OK, boot_select(&s_boot, &s_sel));
    TEST_ASSERT_EQUAL_UINT8(0U, s_sel.slot);
    TEST_ASSERT_EQUAL_HEX32(SLOT, s_sel.addr);
    TEST_ASSERT_EQUAL_HEX32(VERSION, s_sel.version);
}

static bootimg_entry_status_t check_jump(bootimg_entry_t *out)
{
    return cm3_validator_check_jump(&s_validator, &s_sel, s_dev, cm3_flash_guard_refused(&s_guard),
                                    out);
}

/* ------------------------------------------------------------------- the image as selected */

static void test_the_selected_image_passes_and_gives_the_jump_its_table(void)
{
    bootimg_entry_t entry;

    select_slot_a();
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_OK, check_jump(&entry));
    TEST_ASSERT_EQUAL_HEX32(TABLE, entry.table);
    TEST_ASSERT_EQUAL_HEX32(STACK, entry.stack);
    TEST_ASSERT_EQUAL_HEX32((CODE + 8U) | 1U, entry.reset);
    TEST_ASSERT_EQUAL_UINT32(PAYLOAD_SIZE, entry.payload_size);
    /* Select wrote its record through the guard, inside the metadata. */
    TEST_ASSERT_EQUAL_UINT32(0U, cm3_flash_guard_refused(&s_guard));
}

/* ------------------------------------------------------------------------------------ a, b */

static void test_a_a_header_that_no_longer_decodes(void)
{
    select_slot_a();
    psram(SLOT)[0] ^= 0x01U; /* the magic */
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_HEADER, check_jump(NULL));
}

static void test_b_a_header_for_another_target(void)
{
    select_slot_a();
    put_header(IMAGE_TARGET_HOST, VERSION, PAYLOAD_SIZE, s_digest);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_TARGET, check_jump(NULL));
}

static void test_b_a_payload_size_beyond_the_slot(void)
{
    select_slot_a();
    put_header(IMAGE_TARGET_MPS2_AN385, VERSION, FLASH_TABLE_SLOT_SIZE, s_digest);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_SIZE, check_jump(NULL));
}

static void test_b_a_header_of_another_version_than_selected(void)
{
    select_slot_a();
    put_header(IMAGE_TARGET_MPS2_AN385, VERSION + 1U, PAYLOAD_SIZE, s_digest);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_VERSION, check_jump(NULL));
}

/* -------------------------------------------------------------------------------------- c */

static void test_c_a_header_for_another_payload(void)
{
    uint8_t other[SHA256_DIGEST_SIZE];

    select_slot_a();
    (void)memcpy(other, s_digest, sizeof(other));
    other[0] ^= 0x80U;
    put_header(IMAGE_TARGET_MPS2_AN385, VERSION, PAYLOAD_SIZE, other);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ID, check_jump(NULL));
}

static void test_c_a_slot_the_validator_never_accepted(void)
{
    select_slot_a();
    s_sel.addr = FLASH_TABLE_SLOT_B;
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ID, check_jump(NULL));
}

/* -------------------------------------------------------------------------------------- d */

static void test_d_a_stack_moved_into_the_cell(void)
{
    select_slot_a();
    put_word(0U, STACK + 8U);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_STACK, check_jump(NULL));
}

static void test_d_a_reset_handler_without_its_thumb_bit(void)
{
    select_slot_a();
    put_word(1U, CODE + 8U);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_RESET, check_jump(NULL));
}

static void test_d_a_vector_outside_the_payload(void)
{
    select_slot_a();
    put_word(30U, (TABLE + PAYLOAD_SIZE) | 1U);
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_VECTOR, check_jump(NULL));
}

/* -------------------------------------------------------------------------------------- e */

static void test_e_a_write_the_guard_refused(void)
{
    static const uint8_t data[8] = {0};

    select_slot_a();
    TEST_ASSERT_EQUAL(FLASH_E_RANGE,
                      s_dev->program(s_dev->ctx, FLASH_TABLE_SLOT_B, data, sizeof(data)));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_WRITTEN, check_jump(NULL));
}

/* ------------------------------------------------- step 5: select's vector checks, same device */

static void test_select_never_chooses_an_image_whose_table_fails(void)
{
    /* Linked for slot B: its reset handler 1 MiB away from this payload. */
    put_word(1U, (CODE + FLASH_TABLE_SLOT_SIZE) | 1U);
    seal(); /* a valid image to lib/image */
    TEST_ASSERT_EQUAL(BOOT_E_NOTHING_BOOTABLE, boot_select(&s_boot, &s_sel));
    /* The verdict the bootloader's "nothing bootable" line gives (select's last check was of
     * slot B, which is erased). */
    TEST_ASSERT_EQUAL_STRING(
        "bad_vector_table:reset",
        cm3_validator_slot_verdict(s_dev, plat_flash_layout(), cm3_flash_entry_map(), 0U));
}

static void test_the_jump_check_refuses_null_arguments(void)
{
    select_slot_a();
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG, cm3_validator_check_jump(NULL, &s_sel, s_dev, 0U, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      cm3_validator_check_jump(&s_validator, NULL, s_dev, 0U, NULL));
    TEST_ASSERT_EQUAL(BOOTIMG_ENTRY_E_ARG,
                      cm3_validator_check_jump(&s_validator, &s_sel, NULL, 0U, NULL));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_selected_image_passes_and_gives_the_jump_its_table);
    RUN_TEST(test_a_a_header_that_no_longer_decodes);
    RUN_TEST(test_b_a_header_for_another_target);
    RUN_TEST(test_b_a_payload_size_beyond_the_slot);
    RUN_TEST(test_b_a_header_of_another_version_than_selected);
    RUN_TEST(test_c_a_header_for_another_payload);
    RUN_TEST(test_c_a_slot_the_validator_never_accepted);
    RUN_TEST(test_d_a_stack_moved_into_the_cell);
    RUN_TEST(test_d_a_reset_handler_without_its_thumb_bit);
    RUN_TEST(test_d_a_vector_outside_the_payload);
    RUN_TEST(test_e_a_write_the_guard_refused);
    RUN_TEST(test_select_never_chooses_an_image_whose_table_fails);
    RUN_TEST(test_the_jump_check_refuses_null_arguments);
    return UNITY_END();
}
