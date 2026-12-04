/* SPDX-License-Identifier: MIT */
/*
 * plat_wdg_start() on the CMSDK watchdog of the AN385 (cm3_wdg.c), in QEMU, read back from the
 * watchdog's own LOAD and CONTROL registers. The interface (plat_wdg.h): a timeout out of range
 * is refused, and a second start returns false and changes nothing. On the AN385 the watchdog
 * already runs when the image starts, armed by the bootloader with cm3_wdg_arm() (cm3_jump.c),
 * and the image's first start must take that arming over: so the program arms it as the
 * bootloader does, and then starts it as an image does.
 *
 * The tests run in this order and build on each other: the start is once per run, as on the
 * target, and a Unity run is one run. The timeouts are long beside the test's few milliseconds,
 * and main() stops the watchdog before it returns, so its NMI (a fault in a unit test) never
 * comes.
 */
#include <stdbool.h>
#include <stdint.h>

#include "cm3_regs.h"
#include "cm3_wdg.h"
#include "plat_wdg.h"
#include "unity.h"

/* The image's timeout, and another one that a second start must not set. */
#define FIRST_MS  5000U
#define SECOND_MS 3000U

/* The most reads of WDOG_VALUE spent waiting for the count to fall 1 ms: far more than 1 ms of
 * reads takes, far less than FIRST_MS. */
#define SPIN_LIMIT 10000000U

void setUp(void)
{
}

void tearDown(void)
{
}

static void test_a_timeout_out_of_range_before_the_first_start_changes_nothing(void)
{
    cm3_wdg_arm(CM3_WDG_JUMP_LOAD); /* the bootloader, at the jump */

    TEST_ASSERT_FALSE(plat_wdg_start(PLAT_WDG_TIMEOUT_MIN_MS - 1U));
    TEST_ASSERT_FALSE(plat_wdg_start(PLAT_WDG_TIMEOUT_MAX_MS + 1U));
    TEST_ASSERT_EQUAL_HEX32_MESSAGE(CM3_WDG_JUMP_LOAD, WDOG_LOAD,
                                    "a refused start changed the bootloader's timeout");
}

static void test_the_first_start_takes_the_bootloaders_arming_over(void)
{
    TEST_ASSERT_TRUE_MESSAGE(plat_wdg_start(FIRST_MS), "the image's first start was refused");
    TEST_ASSERT_EQUAL_HEX32(FIRST_MS * CM3_WDG_COUNTS_PER_MS, WDOG_LOAD);
    TEST_ASSERT_EQUAL_HEX32(WDOG_CONTROL_INTEN | WDOG_CONTROL_RESEN, WDOG_CONTROL);
}

static void test_a_second_start_returns_false_and_changes_nothing(void)
{
    TEST_ASSERT_FALSE_MESSAGE(plat_wdg_start(SECOND_MS), "a second start was accepted");
    TEST_ASSERT_EQUAL_HEX32_MESSAGE(FIRST_MS * CM3_WDG_COUNTS_PER_MS, WDOG_LOAD,
                                    "a second start changed the timeout");
    /* The ends of the range as well, and a start with the same timeout. */
    TEST_ASSERT_FALSE(plat_wdg_start(PLAT_WDG_TIMEOUT_MIN_MS));
    TEST_ASSERT_FALSE(plat_wdg_start(PLAT_WDG_TIMEOUT_MAX_MS));
    TEST_ASSERT_FALSE(plat_wdg_start(FIRST_MS));
    TEST_ASSERT_EQUAL_HEX32(FIRST_MS * CM3_WDG_COUNTS_PER_MS, WDOG_LOAD);
    TEST_ASSERT_EQUAL_HEX32(WDOG_CONTROL_INTEN | WDOG_CONTROL_RESEN, WDOG_CONTROL);
}

/* "Changes nothing" includes the count: a refused start that still wrote INTCLR would be a
 * hidden kick. The count first falls 1 ms below LOAD (a bounded wait: QEMU's watchdog counts on
 * the virtual clock), so that a reload to LOAD would show. */
static void test_a_refused_start_does_not_restart_the_count(void)
{
    const uint32_t load = FIRST_MS * CM3_WDG_COUNTS_PER_MS;
    const uint32_t below = load - CM3_WDG_COUNTS_PER_MS;

    for (uint32_t spins = 0U; (WDOG_VALUE > below) && (spins < SPIN_LIMIT); spins++) {
        /* wait for the count */
    }
    const uint32_t before = WDOG_VALUE;
    TEST_ASSERT_LESS_OR_EQUAL_UINT32_MESSAGE(below, before, "the watchdog does not count");

    TEST_ASSERT_FALSE(plat_wdg_start(SECOND_MS));
    TEST_ASSERT_LESS_OR_EQUAL_UINT32_MESSAGE(before, WDOG_VALUE,
                                             "a refused start restarted the count");
}

static void test_a_timeout_out_of_range_after_the_first_start_changes_nothing(void)
{
    TEST_ASSERT_FALSE(plat_wdg_start(PLAT_WDG_TIMEOUT_MIN_MS - 1U));
    TEST_ASSERT_FALSE(plat_wdg_start(PLAT_WDG_TIMEOUT_MAX_MS + 1U));
    TEST_ASSERT_EQUAL_HEX32(FIRST_MS * CM3_WDG_COUNTS_PER_MS, WDOG_LOAD);
}

/* No interrupt, no reset: the test is done with the watchdog. A test program may do this; the
 * platform has no call for it, as a running watchdog cannot be stopped. */
static void stop_the_watchdog(void)
{
    WDOG_LOCK = CM3_WDG_UNLOCK;
    WDOG_CONTROL = 0U;
    WDOG_LOCK = CM3_WDG_LOCK;
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_a_timeout_out_of_range_before_the_first_start_changes_nothing);
    RUN_TEST(test_the_first_start_takes_the_bootloaders_arming_over);
    RUN_TEST(test_a_second_start_returns_false_and_changes_nothing);
    RUN_TEST(test_a_refused_start_does_not_restart_the_count);
    RUN_TEST(test_a_timeout_out_of_range_after_the_first_start_changes_nothing);
    stop_the_watchdog();
    return UNITY_END();
}
