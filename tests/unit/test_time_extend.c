/* SPDX-License-Identifier: MIT */
/*
 * platform/common/time_extend.h: the 64-bit extension of the Cortex-M3's 32-bit time base. A
 * simulated down-counter wraps while a reader reads it at every point of its read sequence,
 * with the wrap counted late; the time it returns must never go backwards and must equal the
 * true count.
 */
#include "time_extend.h"
#include "unity.h"

void setUp(void)
{
}

void tearDown(void)
{
}

static void test_without_a_pending_wrap_the_count_is_wraps_and_elapsed(void)
{
    TEST_ASSERT_EQUAL_UINT64(0ULL, time_extend(0U, 0U, false));
    TEST_ASSERT_EQUAL_UINT64(0x00000003FFFFFFFFULL, time_extend(3U, 0xFFFFFFFFU, false));
    TEST_ASSERT_EQUAL_UINT64(0xFFFFFFFF00000005ULL, time_extend(0xFFFFFFFFU, 5U, false));
}

/* The wrap happened, the counter was read after it (a small count), and the code that counts
 * wraps has not run yet: the high word is unchanged, the wrap belongs to the count. */
static void test_a_pending_wrap_read_after_it_is_counted(void)
{
    TEST_ASSERT_EQUAL_UINT64(0x0000000100000000ULL, time_extend(0U, 0U, true));
    TEST_ASSERT_EQUAL_UINT64(0x0000000800000010ULL, time_extend(7U, 0x10U, true));
    TEST_ASSERT_EQUAL_UINT64(0x000000087FFFFFFFULL, time_extend(7U, 0x7FFFFFFFU, true));
}

/* The counter was read just before the wrap (a large count) and the flag just after: the wrap
 * is not yet part of this count. */
static void test_a_pending_wrap_read_before_it_is_not_counted(void)
{
    TEST_ASSERT_EQUAL_UINT64(0x00000007FFFFFFFFULL, time_extend(7U, 0xFFFFFFFFU, true));
    TEST_ASSERT_EQUAL_UINT64(0x0000000780000000ULL, time_extend(7U, TIME_EXTEND_HALF, true));
}

/* A counter that wraps every 2^32 counts and a wrap counter that counts each wrap `late`
 * counts after it. Reads at every count from 2 KiB before three wraps until 2 KiB after the
 * wrap was counted (in steps of 0x10001 while a long-pending wrap waits): each is the true
 * count, and none is below the one before. */
static void test_reads_around_a_wrap_never_go_backwards(void)
{
    static const uint32_t lates[] = {0U, 1U, 1000U, 0x10000000U};

    for (size_t l = 0U; l < (sizeof(lates) / sizeof(lates[0])); l++) {
        uint64_t previous = 0ULL;
        const uint64_t step = (lates[l] > 0x10000U) ? 0x10001ULL : 1ULL;

        for (uint64_t k = 1ULL; k <= 3ULL; k++) {
            const uint64_t wrap = k << 32U;

            for (uint64_t t = wrap - 2048ULL; t < (wrap + lates[l] + 2048ULL); t += step) {
                const uint32_t elapsed = (uint32_t)(t & 0xFFFFFFFFULL);
                const uint32_t wraps_done = (uint32_t)(t >> 32U);
                /* the wraps counted so far: the latest one only `late` counts after it */
                const bool latest_counted = (wraps_done == 0U) || (elapsed >= lates[l]);
                const uint32_t counted = latest_counted ? wraps_done : (wraps_done - 1U);
                const bool pending = counted != wraps_done;
                const uint64_t now = time_extend(counted, elapsed, pending);

                TEST_ASSERT_EQUAL_UINT64(t, now);
                TEST_ASSERT_TRUE(now >= previous);
                previous = now;
            }
        }
    }
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_without_a_pending_wrap_the_count_is_wraps_and_elapsed);
    RUN_TEST(test_a_pending_wrap_read_after_it_is_counted);
    RUN_TEST(test_a_pending_wrap_read_before_it_is_not_counted);
    RUN_TEST(test_reads_around_a_wrap_never_go_backwards);
    return UNITY_END();
}
