/* SPDX-License-Identifier: MIT */
/*
 * The host's side of what the bootloaders share (boot_host.h over platform/common/boot_common.h):
 * the host's layout names the host's images, and the host's configuration is the common one for
 * that layout and the host's flash device; the log goes to the end of its --log-file. The common
 * part itself is tested in tests/unit/test_boot_common.c; fcn_boot's log lines and its decisions
 * in the system tests.
 */
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "boot_host.h"
#include "flash_table.h"
#include "image/image.h"
#include "unity.h"

void setUp(void)
{
}

void tearDown(void)
{
}

/* The bootloader and the flash tool validate for the layout's target, which on the host is the
 * host's: an image for the Cortex-M3 is never started here. */
static void test_the_host_layout_is_the_flash_table_with_the_host_target(void)
{
    const plat_flash_layout_t *layout = plat_flash_layout();

    TEST_ASSERT_EQUAL_UINT32(IMAGE_TARGET_HOST, layout->image_target);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_SIZE, layout->geometry.size);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_SECTOR_SIZE, layout->geometry.sector_size);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_PAGE_SIZE, layout->geometry.page_size);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_UNIT_SIZE, layout->geometry.unit_size);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_META_OFFSET, layout->meta.offset);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_META_SIZE, layout->meta.size);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_SLOT_A, layout->slot[0].offset);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_SLOT_B, layout->slot[1].offset);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_SLOT_SIZE, layout->slot[0].size);
    TEST_ASSERT_EQUAL_UINT32(FLASH_TABLE_SLOT_SIZE, layout->slot[1].size);
}

/* boot_host_config() is boot_common_config() for the host's layout and device (none here: no
 * flash file is open), and the other names are the common functions. */
static void test_the_host_names_are_the_common_functions(void)
{
    boot_config_t host;
    boot_config_t common;
    char text[BOOT_HOST_VERSION_TEXT];
    const boot_selection_t sel = {.slot = 1U,
                                  .trial = true,
                                  .attempt = 1U,
                                  .version = 0x01010000U,
                                  .event = BOOT_EVENT_NONE,
                                  .event_slot = BOOT_NO_SLOT};
    plat_boot_handoff_t h;

    (void)memset(&host, 0xA5, sizeof(host));
    boot_host_config(&host, NULL);
    boot_common_config(&common, plat_flash_layout(), NULL, NULL);
    TEST_ASSERT_NULL(plat_flash_device());
    TEST_ASSERT_EQUAL_MEMORY(&common, &host, sizeof(host));

    boot_host_handoff(&sel, &h);
    TEST_ASSERT_EQUAL_UINT8(1U, h.slot);
    TEST_ASSERT_EQUAL(PLAT_BOOT_TRIAL, h.mode);
    TEST_ASSERT_EQUAL_UINT8(1U, h.attempt);
    TEST_ASSERT_EQUAL_STRING("1.1.0", boot_host_version_text(0x01010000U, text));
    TEST_ASSERT_EQUAL_STRING("B", boot_host_slot_name(1U));
    TEST_ASSERT_EQUAL_STRING("none", boot_host_slot_name(BOOT_NO_SLOT));
}

/* fcn_boot and the test payloads append their log to --log-file (boot_host.h), so a second run
 * keeps the lines of the first. The earlier line is longer than the new one: a file opened at
 * offset 0 without O_APPEND would have it overwritten from its start. The system tests cannot
 * see that, because their harness removes every log before a run. Run last: lib/log's sink
 * stays on the file. */
static void test_the_log_is_appended_to_a_file_that_has_lines(void)
{
    static const char earlier[] = "[     1.000000] I boot: a line of an earlier run, longer than "
                                  "the line that follows it\n";
    const size_t earlier_len = sizeof(earlier) - 1U;
    const char *const tmp = getenv("TMPDIR");
    char path[256];
    char error[256] = {0};
    char text[512] = {0};

    (void)snprintf(path, sizeof(path), "%s/fcn-boot-host-log-XXXXXX",
                   ((tmp != NULL) && (tmp[0] != '\0')) ? tmp : "/tmp");

    const int fd = mkstemp(path);

    TEST_ASSERT_TRUE(fd >= 0);
    TEST_ASSERT_EQUAL_INT((int)earlier_len, (int)write(fd, earlier, earlier_len));
    TEST_ASSERT_EQUAL_INT(0, close(fd));

    TEST_ASSERT_TRUE_MESSAGE(boot_host_log_open(path, LOG_LEVEL_INFO, error, sizeof(error)), error);
    LOG_INF("probe", "x");

    const int in = open(path, O_RDONLY | O_CLOEXEC);

    TEST_ASSERT_TRUE(in >= 0);
    const ssize_t got = read(in, text, sizeof(text) - 1U);
    (void)close(in);
    (void)unlink(path);

    /* The earlier line as it was, then the new line: "[seconds.micros] I probe: x". */
    TEST_ASSERT_TRUE(got > (ssize_t)earlier_len);
    TEST_ASSERT_EQUAL_MEMORY(earlier, text, earlier_len);
    TEST_ASSERT_EQUAL_CHAR('[', text[earlier_len]);
    TEST_ASSERT_EQUAL_STRING("] I probe: x\n", strchr(&text[earlier_len], ']'));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_host_layout_is_the_flash_table_with_the_host_target);
    RUN_TEST(test_the_host_names_are_the_common_functions);
    RUN_TEST(test_the_log_is_appended_to_a_file_that_has_lines);
    return UNITY_END();
}
