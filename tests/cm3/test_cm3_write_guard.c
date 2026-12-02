/* SPDX-License-Identifier: MIT */
/*
 * The bootloader's write guard (cm3_flash.h, THE WRITE GUARD) in QEMU, over the real device: the
 * NOR model on the AN385's PSRAM at 0x21000000 (cm3_flash_open()). The guard passes reads and
 * passes programs and erases inside its area only; one that reaches outside, even by one unit,
 * changes nothing, answers FLASH_E_RANGE and is counted. The jump check (e) trusts that count to
 * prove the slots unchanged since select validated them, so each refusal here is checked on the
 * PSRAM itself, not only on the status.
 *
 * A QEMU-only program (the guard is part of the cm3 board layer); the PSRAM is plain RAM in a
 * unit test's QEMU process, set to erased by setUp().
 */
#include <stdint.h>
#include <string.h>

#include "cm3_flash.h"
#include "flash_table.h"
#include "plat_flash.h"
#include "unity.h"

#define META_END (FLASH_TABLE_META_OFFSET + FLASH_TABLE_META_SIZE)
#define UNIT     FLASH_TABLE_UNIT_SIZE
#define SECTOR   FLASH_TABLE_SECTOR_SIZE

static cm3_flash_guard_t s_guard;
static const flash_dev_t *s_dev;   /* the guarded device */
static const flash_dev_t *s_inner; /* the device over the PSRAM */
static const uint8_t DATA[16] = {0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
                                 0x18, 0x19, 0x1A, 0x1B, 0x1C, 0x1D, 0x1E, 0x1F};

/* The PSRAM: the flash is RAM, which is how the test sees what the device holds. */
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

/* `len` bytes at device address `addr` are erased. */
static void assert_erased(uint32_t addr, uint32_t len)
{
    for (uint32_t i = 0U; i < len; i++) {
        TEST_ASSERT_EQUAL_HEX8_MESSAGE(0xFF, psram(addr)[i], "the guard let a write through");
    }
}

void setUp(void)
{
    (void)memset(psram(0U), 0xFF, FLASH_TABLE_SIZE);
    TEST_ASSERT_TRUE(cm3_flash_open(no_wait));
    s_inner = plat_flash_device();
    TEST_ASSERT_NOT_NULL(s_inner);
    s_dev = cm3_flash_guard_init(&s_guard, s_inner, plat_flash_layout()->meta);
    TEST_ASSERT_NOT_NULL(s_dev);
}

void tearDown(void)
{
}

static void test_the_bootloaders_guard_allows_the_metadata_only(void)
{
    const plat_flash_area_t meta = plat_flash_layout()->meta;

    TEST_ASSERT_EQUAL_HEX32(FLASH_TABLE_META_OFFSET, meta.offset);
    TEST_ASSERT_EQUAL_HEX32(FLASH_TABLE_META_SIZE, meta.size);
    TEST_ASSERT_EQUAL_HEX32(FLASH_TABLE_META_SIZE, s_guard.allowed.size);
    TEST_ASSERT_EQUAL_UINT32(0U, cm3_flash_guard_refused(&s_guard));
    /* The geometry is the device's. */
    TEST_ASSERT_EQUAL_MEMORY(&s_inner->geometry, &s_dev->geometry, sizeof(flash_geometry_t));
}

static void test_programs_and_erases_inside_the_metadata_pass(void)
{
    TEST_ASSERT_EQUAL(FLASH_OK, s_dev->program(s_dev->ctx, 0U, DATA, sizeof(DATA)));
    TEST_ASSERT_EQUAL_MEMORY(DATA, psram(0U), sizeof(DATA));
    /* The last unit of the metadata. */
    TEST_ASSERT_EQUAL(FLASH_OK, s_dev->program(s_dev->ctx, META_END - UNIT, DATA, UNIT));
    TEST_ASSERT_EQUAL_MEMORY(DATA, psram(META_END - UNIT), UNIT);
    TEST_ASSERT_EQUAL(FLASH_OK, s_dev->erase(s_dev->ctx, META_END - SECTOR));
    assert_erased(META_END - SECTOR, SECTOR);
    TEST_ASSERT_EQUAL_UINT32(0U, cm3_flash_guard_refused(&s_guard));
}

static void test_a_program_into_a_slot_changes_nothing_and_is_counted(void)
{
    TEST_ASSERT_EQUAL(FLASH_E_RANGE,
                      s_dev->program(s_dev->ctx, FLASH_TABLE_SLOT_A, DATA, sizeof(DATA)));
    assert_erased(FLASH_TABLE_SLOT_A, sizeof(DATA));
    TEST_ASSERT_EQUAL_UINT32(1U, cm3_flash_guard_refused(&s_guard));
    TEST_ASSERT_EQUAL(FLASH_E_RANGE,
                      s_dev->program(s_dev->ctx, FLASH_TABLE_SLOT_B + 0x100U, DATA, UNIT));
    assert_erased(FLASH_TABLE_SLOT_B + 0x100U, UNIT);
    TEST_ASSERT_EQUAL_UINT32(2U, cm3_flash_guard_refused(&s_guard));
}

static void test_a_program_across_the_end_of_the_metadata_changes_nothing(void)
{
    /* One unit inside, one outside: neither is written. */
    TEST_ASSERT_EQUAL(FLASH_E_RANGE, s_dev->program(s_dev->ctx, META_END - UNIT, DATA, 2U * UNIT));
    assert_erased(META_END - UNIT, 2U * UNIT);
    TEST_ASSERT_EQUAL_UINT32(1U, cm3_flash_guard_refused(&s_guard));
}

static void test_an_erase_of_a_slot_sector_changes_nothing_and_is_counted(void)
{
    /* Something in the slot, written past the guard (the factory's image). */
    TEST_ASSERT_EQUAL(FLASH_OK, s_inner->program(s_inner->ctx, FLASH_TABLE_SLOT_B, DATA, UNIT));
    TEST_ASSERT_EQUAL(FLASH_E_RANGE, s_dev->erase(s_dev->ctx, FLASH_TABLE_SLOT_B));
    TEST_ASSERT_EQUAL_MEMORY(DATA, psram(FLASH_TABLE_SLOT_B), UNIT);
    /* The first sector after the metadata too. */
    TEST_ASSERT_EQUAL(FLASH_E_RANGE, s_dev->erase(s_dev->ctx, META_END));
    TEST_ASSERT_EQUAL_UINT32(2U, cm3_flash_guard_refused(&s_guard));
}

static void test_reads_pass_everywhere(void)
{
    uint8_t got[sizeof(DATA)];

    TEST_ASSERT_EQUAL(FLASH_OK,
                      s_inner->program(s_inner->ctx, FLASH_TABLE_SLOT_A, DATA, sizeof(DATA)));
    TEST_ASSERT_EQUAL(FLASH_OK, s_dev->read(s_dev->ctx, FLASH_TABLE_SLOT_A, got, sizeof(got)));
    TEST_ASSERT_EQUAL_MEMORY(DATA, got, sizeof(got));
    TEST_ASSERT_EQUAL_UINT32(0U, cm3_flash_guard_refused(&s_guard));
}

static void test_a_guard_is_refused_for_bad_arguments(void)
{
    cm3_flash_guard_t guard;
    const plat_flash_area_t outside = {.offset = FLASH_TABLE_SIZE - SECTOR, .size = 2U * SECTOR};
    const plat_flash_area_t empty = {.offset = 0U, .size = 0U};

    TEST_ASSERT_NULL(cm3_flash_guard_init(NULL, s_inner, plat_flash_layout()->meta));
    TEST_ASSERT_NULL(cm3_flash_guard_init(&guard, NULL, plat_flash_layout()->meta));
    TEST_ASSERT_NULL(cm3_flash_guard_init(&guard, s_inner, outside));
    TEST_ASSERT_NULL(cm3_flash_guard_init(&guard, s_inner, empty));
    TEST_ASSERT_EQUAL_UINT32(0U, cm3_flash_guard_refused(NULL));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_bootloaders_guard_allows_the_metadata_only);
    RUN_TEST(test_programs_and_erases_inside_the_metadata_pass);
    RUN_TEST(test_a_program_into_a_slot_changes_nothing_and_is_counted);
    RUN_TEST(test_a_program_across_the_end_of_the_metadata_changes_nothing);
    RUN_TEST(test_an_erase_of_a_slot_sector_changes_nothing_and_is_counted);
    RUN_TEST(test_reads_pass_everywhere);
    RUN_TEST(test_a_guard_is_refused_for_bad_arguments);
    return UNITY_END();
}
