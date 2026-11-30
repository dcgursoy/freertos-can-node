/* SPDX-License-Identifier: MIT */
/*
 * What every bootloader shares (platform/common/boot_common.h): lib/boot's configuration from a
 * flash layout, the hand-off from a selection, the texts of a version and a slot, lib/image's
 * verdict on a slot for the layout's target, and the lines of the boot log, which must read as
 * the host's fcn_boot has always written them (the expected lines below are those of its log).
 * The flash is lib/flash's NOR model over the test's RAM, with a layout of its own: the same
 * geometry as the host's, smaller slots, so that the test also fits the Cortex-M3 in QEMU.
 */
#include <stdio.h>
#include <string.h>

#include "boot_common.h"
#include "bootimg/bootimg.h"
#include "flash/nor.h"
#include "flash_table.h"
#include "image/image.h"
#include "log/log.h"
#include "retained_cell.h"
#include "sha256/sha256.h"
#include "unity.h"

/* ---------------------------------------------------------------------------- the layout */

#define SECTOR    4096U
#define META_SIZE (2U * SECTOR)
#define SLOT_A    META_SIZE
#define SLOT_SIZE (4U * SECTOR)
#define SLOT_B    (SLOT_A + SLOT_SIZE)
#define DEV_SIZE  (SLOT_B + SLOT_SIZE)

static plat_flash_layout_t s_layout;
static uint8_t s_mem[DEV_SIZE];
static uint32_t s_erase_counts[DEV_SIZE / SECTOR];
static nor_t s_nor;
static flash_dev_t s_dev;
static boot_t s_boot;
static bootimg_t s_validator;

static void make_layout(uint32_t target)
{
    (void)memset(&s_layout, 0, sizeof(s_layout));
    s_layout.geometry = (flash_geometry_t){
        .size = DEV_SIZE, .sector_size = SECTOR, .page_size = 256U, .unit_size = 8U};
    s_layout.meta = (plat_flash_area_t){.offset = 0U, .size = META_SIZE};
    s_layout.slot[0] = (plat_flash_area_t){.offset = SLOT_A, .size = SLOT_SIZE};
    s_layout.slot[1] = (plat_flash_area_t){.offset = SLOT_B, .size = SLOT_SIZE};
    s_layout.image_target = target;
}

static void erased_flash(void)
{
    const nor_config_t config = {.geometry = s_layout.geometry,
                                 .timing = {.page_program_ns = 0U, .sector_erase_ns = 0U},
                                 .memory = s_mem,
                                 .erase_counts = s_erase_counts};

    (void)memset(s_mem, 0xFF, sizeof(s_mem));
    TEST_ASSERT_TRUE(nor_init(&s_nor, &config));
    nor_device(&s_nor, &s_dev);
}

/* An image for `target` with `version` and a payload of 1000 bytes into the slot at `addr`,
 * written behind the model's back, as a factory programs a part. */
static void put_image(uint32_t addr, uint32_t target, uint32_t version)
{
    image_header_t header;
    uint8_t digest[SHA256_DIGEST_SIZE];
    uint8_t *payload = &s_mem[addr + IMAGE_PAYLOAD_OFFSET];

    for (uint32_t i = 0U; i < 1000U; i++) {
        payload[i] = (uint8_t)(i * 7U);
    }

    TEST_ASSERT_TRUE(sha256_compute(payload, 1000U, digest));
    TEST_ASSERT_TRUE(image_header_init(&header, target, version, 1000U, digest));
    TEST_ASSERT_TRUE(image_header_encode(&header, &s_mem[addr]));
}

/* lib/boot on the flash with images for the layout's target. */
static void start_boot(void)
{
    boot_validator_t validator;
    boot_config_t config;

    TEST_ASSERT_TRUE(bootimg_init(&s_validator, s_layout.image_target, &validator));
    boot_common_config(&config, &s_layout, &s_dev, &validator);
    TEST_ASSERT_EQUAL(BOOT_OK, boot_init(&s_boot, &config));
}

/* ------------------------------------------------------------------------------- the log */

#define LINES     8U
#define LINE_SIZE (LOG_LINE_MAX + 1U)

static char s_lines[LINES][LINE_SIZE];
static uint32_t s_line_count;

static void sink(const char *line, size_t len)
{
    if ((s_line_count < LINES) && (len < LINE_SIZE)) {
        (void)memcpy(s_lines[s_line_count], line, len);
        s_lines[s_line_count][len] = '\0';
    }

    s_line_count++;
}

/* The lines logged since the last call, one by one, stamped 0 (no time source). */
static void assert_lines(const char *const *expect, uint32_t count)
{
    TEST_ASSERT_EQUAL_UINT32(count, s_line_count);

    for (uint32_t i = 0U; i < count; i++) {
        TEST_ASSERT_EQUAL_STRING(expect[i], s_lines[i]);
    }

    s_line_count = 0U;
}

void setUp(void)
{
    make_layout(IMAGE_TARGET_HOST);
    erased_flash();
    s_line_count = 0U;
    log_init(sink, NULL, LOG_LEVEL_INFO);
}

void tearDown(void)
{
    log_init(NULL, NULL, LOG_LEVEL_INFO);
}

/* ------------------------------------------------------------------------- the configuration */

static boot_check_t no_step(void *ctx, boot_image_info_t *info)
{
    (void)ctx;
    (void)info;
    return BOOT_CHECK_INVALID;
}

static void test_the_configuration_is_the_layouts_areas_and_device(void)
{
    static int s_ctx;
    const boot_validator_t validator = {.ctx = &s_ctx, .start = NULL, .step = no_step};
    boot_config_t config;

    (void)memset(&config, 0xA5, sizeof(config));
    boot_common_config(&config, &s_layout, &s_dev, &validator);
    TEST_ASSERT_EQUAL_PTR(&s_dev, config.dev);
    TEST_ASSERT_EQUAL_UINT32(0U, config.meta_addr);
    TEST_ASSERT_EQUAL_UINT32(2U, config.meta_sectors);
    TEST_ASSERT_EQUAL_UINT32(SLOT_A, config.slot[0].addr);
    TEST_ASSERT_EQUAL_UINT32(SLOT_SIZE, config.slot[0].size);
    TEST_ASSERT_EQUAL_UINT32(SLOT_B, config.slot[1].addr);
    TEST_ASSERT_EQUAL_UINT32(SLOT_SIZE, config.slot[1].size);
    TEST_ASSERT_EQUAL_PTR(&s_ctx, config.validator.ctx);
    TEST_ASSERT_NULL(config.validator.start);
    TEST_ASSERT_EQUAL_PTR(no_step, config.validator.step);

    /* No validator and no device: a configuration that only describes, which boot_init()
     * refuses without a device. */
    (void)memset(&config, 0xA5, sizeof(config));
    boot_common_config(&config, &s_layout, NULL, NULL);
    TEST_ASSERT_NULL(config.dev);
    TEST_ASSERT_NULL(config.validator.ctx);
    TEST_ASSERT_NULL(config.validator.start);
    TEST_ASSERT_NULL(config.validator.step);
    TEST_ASSERT_NOT_EQUAL(BOOT_OK, boot_init(&s_boot, &config));
}

/* The host's table (flash_table.h), as both platforms' layouts give it: two metadata sectors,
 * then the two slots of 1 MiB. */
static void test_the_configuration_of_the_flash_table(void)
{
    plat_flash_layout_t table;
    boot_config_t config;

    (void)memset(&table, 0, sizeof(table));
    table.geometry = (flash_geometry_t){.size = FLASH_TABLE_SIZE,
                                        .sector_size = FLASH_TABLE_SECTOR_SIZE,
                                        .page_size = FLASH_TABLE_PAGE_SIZE,
                                        .unit_size = FLASH_TABLE_UNIT_SIZE};
    table.meta =
        (plat_flash_area_t){.offset = FLASH_TABLE_META_OFFSET, .size = FLASH_TABLE_META_SIZE};
    table.slot[0] =
        (plat_flash_area_t){.offset = FLASH_TABLE_SLOT_A, .size = FLASH_TABLE_SLOT_SIZE};
    table.slot[1] =
        (plat_flash_area_t){.offset = FLASH_TABLE_SLOT_B, .size = FLASH_TABLE_SLOT_SIZE};
    boot_common_config(&config, &table, NULL, NULL);
    TEST_ASSERT_EQUAL_UINT32(0x000000U, config.meta_addr);
    TEST_ASSERT_EQUAL_UINT32(2U, config.meta_sectors);
    TEST_ASSERT_EQUAL_UINT32(0x002000U, config.slot[0].addr);
    TEST_ASSERT_EQUAL_UINT32(0x102000U, config.slot[1].addr);
    TEST_ASSERT_EQUAL_UINT32(0x100000U, config.slot[1].size);
    TEST_ASSERT_EQUAL_UINT32(514U, FLASH_TABLE_SECTOR_COUNT);
}

/* -------------------------------------------------------------------------------- the hand-off */

static void test_the_handoff_says_what_the_selection_decided(void)
{
    const boot_selection_t trial = {.slot = 1U,
                                    .trial = true,
                                    .attempt = 2U,
                                    .version = 0x01020003U,
                                    .addr = SLOT_B,
                                    .size = SLOT_SIZE,
                                    .event = BOOT_EVENT_NONE,
                                    .event_slot = BOOT_NO_SLOT,
                                    .write_status = BOOT_OK};
    const boot_selection_t fallback = {.slot = 0U,
                                       .trial = false,
                                       .attempt = 3U, /* not a trial: the hand-off says 0 */
                                       .version = 0x01000000U,
                                       .event = BOOT_EVENT_FALLBACK,
                                       .event_slot = 0U,
                                       .write_status = BOOT_E_FLASH};
    plat_boot_handoff_t h;
    plat_retained_cell_t cell;

    (void)memset(&h, 0xA5, sizeof(h));
    boot_common_handoff(&trial, &h);
    TEST_ASSERT_EQUAL_UINT8(1U, h.slot);
    TEST_ASSERT_EQUAL(PLAT_BOOT_TRIAL, h.mode);
    TEST_ASSERT_EQUAL_UINT8(2U, h.attempt);
    TEST_ASSERT_EQUAL_HEX32(0x01020003U, h.image_version);
    TEST_ASSERT_EQUAL(PLAT_BOOT_EVENT_NONE, h.event);
    TEST_ASSERT_EQUAL_UINT8(PLAT_HANDOFF_NO_SLOT, h.event_slot);
    TEST_ASSERT_EQUAL_UINT8(0U, h.select_write_error);
    retained_cell_initialise(&cell);
    TEST_ASSERT_TRUE(retained_cell_set_handoff(&cell, &h)); /* one the image takes */

    boot_common_handoff(&fallback, &h);
    TEST_ASSERT_EQUAL_UINT8(0U, h.slot);
    TEST_ASSERT_EQUAL(PLAT_BOOT_CONFIRMED, h.mode);
    TEST_ASSERT_EQUAL_UINT8(0U, h.attempt);
    TEST_ASSERT_EQUAL_HEX32(0x01000000U, h.image_version);
    TEST_ASSERT_EQUAL(PLAT_BOOT_EVENT_FALLBACK, h.event);
    TEST_ASSERT_EQUAL_UINT8(0U, h.event_slot);
    TEST_ASSERT_EQUAL_UINT8((uint8_t)BOOT_E_FLASH, h.select_write_error);
    TEST_ASSERT_TRUE(retained_cell_set_handoff(&cell, &h));
}

/* ---------------------------------------------------------------------------------- the texts */

static void test_versions_and_slots_have_their_texts(void)
{
    char text[BOOT_COMMON_VERSION_TEXT];

    TEST_ASSERT_EQUAL_STRING("1.2.3", boot_common_version_text(0x01020003U, text));
    TEST_ASSERT_EQUAL_STRING("0.0.0", boot_common_version_text(0U, text));
    /* The longest: it fits BOOT_COMMON_VERSION_TEXT with its terminating zero. */
    TEST_ASSERT_EQUAL_STRING("255.255.65535", boot_common_version_text(0xFFFFFFFFU, text));
    TEST_ASSERT_EQUAL_PTR(text, boot_common_version_text(1U, text));

    /* The text the host's bootloader wrote with snprintf() before the move, for every width of
     * each field: the same characters and the same terminating zero. */
    static const uint8_t bytes[] = {0U, 1U, 9U, 10U, 99U, 100U, 254U, 255U};
    static const uint16_t patches[] = {0U,   1U,    9U,    10U,    99U,    100U,
                                       999U, 1000U, 9999U, 10000U, 65534U, 65535U};

    for (uint32_t ma = 0U; ma < sizeof(bytes); ma++) {
        for (uint32_t mi = 0U; mi < sizeof(bytes); mi++) {
            for (uint32_t pa = 0U; pa < (sizeof(patches) / sizeof(patches[0])); pa++) {
                const uint32_t version = image_version_make(bytes[ma], bytes[mi], patches[pa]);
                char expect[BOOT_COMMON_VERSION_TEXT];

                (void)memset(text, 0x5A, sizeof(text));
                (void)snprintf(expect, sizeof(expect), "%u.%u.%u", (unsigned int)bytes[ma],
                               (unsigned int)bytes[mi], (unsigned int)patches[pa]);
                TEST_ASSERT_EQUAL_STRING(expect, boot_common_version_text(version, text));
            }
        }
    }

    TEST_ASSERT_EQUAL_STRING("A", boot_common_slot_name(0U));
    TEST_ASSERT_EQUAL_STRING("B", boot_common_slot_name(1U));
    TEST_ASSERT_EQUAL_STRING("none", boot_common_slot_name(2U));
    TEST_ASSERT_EQUAL_STRING("none", boot_common_slot_name(BOOT_NO_SLOT));
}

/* The verdict validates for the layout's target: an image for the other one is "bad_target". */
static void test_the_verdict_on_a_slot_is_for_the_layouts_target(void)
{
    put_image(SLOT_A, IMAGE_TARGET_HOST, 0x01000000U);
    put_image(SLOT_B, IMAGE_TARGET_MPS2_AN385, 0x01000000U);

    TEST_ASSERT_EQUAL_STRING("ok", boot_common_slot_verdict(&s_dev, &s_layout, 0U));
    TEST_ASSERT_EQUAL_STRING("bad_target", boot_common_slot_verdict(&s_dev, &s_layout, 1U));

    make_layout(IMAGE_TARGET_MPS2_AN385);
    TEST_ASSERT_EQUAL_STRING("bad_target", boot_common_slot_verdict(&s_dev, &s_layout, 0U));
    TEST_ASSERT_EQUAL_STRING("ok", boot_common_slot_verdict(&s_dev, &s_layout, 1U));

    erased_flash();
    TEST_ASSERT_EQUAL_STRING("bad_magic", boot_common_slot_verdict(&s_dev, &s_layout, 0U));
}

/* ------------------------------------------------------------------------- the log lines */

static void test_every_selection_is_logged_as_the_host_bootloader_logs_it(void)
{
    static const char *const nothing[] = {
        "[     0.000000] I boot: select: slot none, the confirmed image, image 0.0.0\n"};
    static const char *const adopt[] = {
        "[     0.000000] I boot: select: adopted the image in slot A as the confirmed one "
        "(factory state)\n",
        "[     0.000000] I boot: select: slot A, the confirmed image, image 1.0.0\n"};
    static const char *const rollback[] = {
        "[     0.000000] W boot: select: rolled back: the trial in slot B used its 3 attempts "
        "without confirming itself and is rejected\n",
        "[     0.000000] I boot: select: slot A, the confirmed image, image 1.0.0\n"};
    static const char *const reject[] = {
        "[     0.000000] W boot: select: rolled back: the trial in slot B does not validate and "
        "is rejected\n",
        "[     0.000000] I boot: select: slot A, the confirmed image, image 1.0.0\n"};
    static const char *const fallback_to_a[] = {
        "[     0.000000] W boot: select: fell back: the confirmed image in slot B does not "
        "validate; the one before it, in slot A, is confirmed again\n",
        "[     0.000000] I boot: select: slot A, the confirmed image, image 1.0.0\n"};
    static const char *const fallback_to_b[] = {
        "[     0.000000] W boot: select: fell back: the confirmed image in slot A does not "
        "validate; the one before it, in slot B, is confirmed again\n",
        "[     0.000000] I boot: select: slot B, the confirmed image, image 1.0.0\n"};
    static const char *const write_failed[] = {
        "[     0.000000] W boot: select: rolled back: the trial in slot B does not validate and "
        "is rejected\n",
        "[     0.000000] W boot: select: its write failed (flash): the confirmed image is "
        "started\n",
        "[     0.000000] I boot: select: slot A, the confirmed image, image 1.0.0\n"};
    static const char *const trial[] = {
        "[     0.000000] I boot: select: slot B as a trial, attempt 2 of 3, image 1.1.0\n"};
    const boot_selection_t none = {.slot = BOOT_NO_SLOT, .event_slot = BOOT_NO_SLOT};
    boot_selection_t sel = {.slot = 0U, .version = 0x01000000U, .event_slot = 1U};

    boot_common_log_selection(&none);
    assert_lines(nothing, 1U);

    sel.event = BOOT_EVENT_ADOPT;
    sel.event_slot = 0U;
    boot_common_log_selection(&sel);
    assert_lines(adopt, 2U);

    sel.event = BOOT_EVENT_ROLLBACK;
    sel.event_slot = 1U;
    boot_common_log_selection(&sel);
    assert_lines(rollback, 2U);

    sel.event = BOOT_EVENT_REJECT;
    boot_common_log_selection(&sel);
    assert_lines(reject, 2U);

    sel.event = BOOT_EVENT_FALLBACK; /* its slot is the one fallen back to */
    sel.event_slot = 0U;
    boot_common_log_selection(&sel);
    assert_lines(fallback_to_a, 2U);

    sel.slot = 1U;
    sel.event_slot = 1U;
    boot_common_log_selection(&sel);
    assert_lines(fallback_to_b, 2U);

    sel.slot = 0U;
    sel.event = BOOT_EVENT_REJECT;
    sel.event_slot = 1U;
    sel.write_status = BOOT_E_FLASH;
    boot_common_log_selection(&sel);
    assert_lines(write_failed, 3U);

    const boot_selection_t b_trial = {.slot = 1U,
                                      .trial = true,
                                      .attempt = 2U,
                                      .version = 0x01010000U,
                                      .event = BOOT_EVENT_NONE,
                                      .event_slot = BOOT_NO_SLOT};
    boot_common_log_selection(&b_trial);
    assert_lines(trial, 1U);
}

/* A read that fails, with garbage where its bytes would have gone. */
static flash_status_t no_read(void *ctx, uint32_t addr, uint8_t *dst, uint32_t len)
{
    (void)ctx;
    (void)addr;
    (void)memset(dst, 0xA5, len);
    return FLASH_E_POWER_LOST;
}

/* The metadata line in each form: the factory state, a record (with "-" for a slot whose state
 * names no image: empty, being written), and metadata that cannot be read. */
static void test_the_metadata_are_logged_as_the_host_bootloader_logs_them(void)
{
    static const char *const factory[] = {
        "[     0.000000] I boot: metadata: factory state (no valid record in 0 entries used)\n"};
    static const char *const adopted[] = {
        "[     0.000000] I boot: metadata: record 1 (adopt of slot A) of 1 valid, slot A "
        "confirmed 1.0.0, slot B empty -, trial attempts used 0 of 3\n"};
    static const char *const writing[] = {
        "[     0.000000] I boot: metadata: record 2 (begin of slot B) of 2 valid, slot A "
        "confirmed 1.0.0, slot B writing -, trial attempts used 0 of 3\n"};
    static const char *const unreadable[] = {"[     0.000000] W boot: metadata: cannot be read\n"};
    boot_selection_t sel;
    boot_writer_t writer;

    put_image(SLOT_A, IMAGE_TARGET_HOST, 0x01000000U);
    start_boot();
    boot_common_log_metadata(&s_boot);
    assert_lines(factory, 1U);

    TEST_ASSERT_EQUAL(BOOT_OK, boot_select(&s_boot, &sel));
    TEST_ASSERT_EQUAL(BOOT_EVENT_ADOPT, sel.event);
    boot_common_log_metadata(&s_boot);
    assert_lines(adopted, 1U);

    TEST_ASSERT_EQUAL(BOOT_OK, boot_writer_begin(&writer, &s_boot, 1U, 2000U));
    boot_common_log_metadata(&s_boot);
    assert_lines(writing, 1U);

    s_dev.read = no_read;
    start_boot();
    boot_common_log_metadata(&s_boot);
    assert_lines(unreadable, 1U);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_configuration_is_the_layouts_areas_and_device);
    RUN_TEST(test_the_configuration_of_the_flash_table);
    RUN_TEST(test_the_handoff_says_what_the_selection_decided);
    RUN_TEST(test_versions_and_slots_have_their_texts);
    RUN_TEST(test_the_verdict_on_a_slot_is_for_the_layouts_target);
    RUN_TEST(test_every_selection_is_logged_as_the_host_bootloader_logs_it);
    RUN_TEST(test_the_metadata_are_logged_as_the_host_bootloader_logs_them);
    return UNITY_END();
}
