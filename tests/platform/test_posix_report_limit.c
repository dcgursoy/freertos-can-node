/* SPDX-License-Identifier: MIT */
/*
 * Tests of the rate limit of a repeated log line (platform/posix/posix_report_limit.h), which
 * the CAN transport's failures go through (docs/can-simulation.md, When the transport fails):
 * the first failure reported at once, then at most one report an interval, each with the
 * failures since the last one. The test passes the times itself, so no clock and no load on
 * the host changes a verdict.
 */
#include <stdint.h>

#include "posix_report_limit.h"
#include "unity.h"

/* The transport's interval (posix_can.c: TRANSPORT_REPORT_INTERVAL_NS) and a start time that
 * is not 0, as CLOCK_MONOTONIC is not. */
#define INTERVAL_NS 1000000000ULL
#define T0_NS       5000000000ULL
#define MS          1000000ULL

static posix_report_limit_t s_limit;

void setUp(void)
{
    posix_report_limit_init(&s_limit, INTERVAL_NS);
}

void tearDown(void)
{
}

static void test_the_first_failure_is_reported_at_once_alone(void)
{
    TEST_ASSERT_EQUAL_UINT64(1U, posix_report_limit_count(&s_limit, T0_NS));
}

/* A failure at time 0 is reported too: "no report before" starts at 0, not after it. */
static void test_the_first_failure_is_reported_even_at_time_zero(void)
{
    TEST_ASSERT_EQUAL_UINT64(1U, posix_report_limit_count(&s_limit, 0U));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, INTERVAL_NS - 1U));
    TEST_ASSERT_EQUAL_UINT64(2U, posix_report_limit_count(&s_limit, INTERVAL_NS));
}

/* The failures within an interval of a report wait; the first one an interval after it, to
 * the nanosecond, is reported with all of them and itself. */
static void test_failures_within_the_interval_wait_for_the_next_report(void)
{
    TEST_ASSERT_EQUAL_UINT64(1U, posix_report_limit_count(&s_limit, T0_NS));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, T0_NS));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, T0_NS + MS));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, T0_NS + INTERVAL_NS - 1U));
    TEST_ASSERT_EQUAL_UINT64(4U, posix_report_limit_count(&s_limit, T0_NS + INTERVAL_NS));

    /* The next interval runs from that report, not from the first one. */
    TEST_ASSERT_EQUAL_UINT64(0U,
                             posix_report_limit_count(&s_limit, T0_NS + (2U * INTERVAL_NS) - 1U));
    TEST_ASSERT_EQUAL_UINT64(2U, posix_report_limit_count(&s_limit, T0_NS + (2U * INTERVAL_NS)));
}

/* A failure after a quiet spell longer than the interval is reported at once, with the ones
 * held back before the spell. */
static void test_a_failure_after_a_quiet_spell_is_reported_at_once(void)
{
    TEST_ASSERT_EQUAL_UINT64(1U, posix_report_limit_count(&s_limit, T0_NS));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, T0_NS + (500U * MS)));
    TEST_ASSERT_EQUAL_UINT64(2U, posix_report_limit_count(&s_limit, T0_NS + (60U * INTERVAL_NS)));
    TEST_ASSERT_EQUAL_UINT64(0U,
                             posix_report_limit_count(&s_limit, T0_NS + (61U * INTERVAL_NS) - 1U));
}

/* A failure every 3 ms for 10.5 s: one report at the start and one a second after each
 * report, at the first failure that comes then. The reports are an interval or more apart, at
 * most an interval plus one gap between failures, and their counts add up to every failure but
 * those after the last report. */
static void test_a_steady_stream_of_failures_gives_one_report_a_second(void)
{
    const uint64_t gap_ns = 3U * MS;
    const uint64_t failures = 3500U;
    uint64_t reports = 0U;
    uint64_t reported = 0U;
    uint64_t last_report_ns = 0U;
    uint64_t now_ns = T0_NS;

    for (uint64_t i = 0U; i < failures; i++) {
        const uint64_t count = posix_report_limit_count(&s_limit, now_ns);

        if (count != 0U) {
            if (reports == 0U) {
                TEST_ASSERT_EQUAL_UINT64(T0_NS, now_ns);
                TEST_ASSERT_EQUAL_UINT64(1U, count);
            } else {
                TEST_ASSERT_GREATER_OR_EQUAL_UINT64(last_report_ns + INTERVAL_NS, now_ns);
                TEST_ASSERT_LESS_THAN_UINT64(last_report_ns + INTERVAL_NS + gap_ns, now_ns);
                /* 1 s at 3 ms: 333 or 334 failures, the reported one included. */
                TEST_ASSERT_UINT64_WITHIN(1U, 334U, count);
            }

            reports++;
            reported += count;
            last_report_ns = now_ns;
        }

        now_ns += gap_ns;
    }

    /* At 0 s, then at 1.002, 2.004, ..., 10.020 s (the first multiple of 3 ms at or after a
     * second past the last report). */
    TEST_ASSERT_EQUAL_UINT64(11U, reports);
    TEST_ASSERT_EQUAL_UINT64(failures - ((now_ns - gap_ns - last_report_ns) / gap_ns), reported);
}

/* init starts afresh: a failure held back before it is not carried into the next report, and
 * the next failure is reported at once although the interval has not passed. */
static void test_init_starts_afresh(void)
{
    TEST_ASSERT_EQUAL_UINT64(1U, posix_report_limit_count(&s_limit, T0_NS));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, T0_NS + MS));

    posix_report_limit_init(&s_limit, INTERVAL_NS);

    TEST_ASSERT_EQUAL_UINT64(1U, posix_report_limit_count(&s_limit, T0_NS + (2U * MS)));
    TEST_ASSERT_EQUAL_UINT64(0U, posix_report_limit_count(&s_limit, T0_NS + (3U * MS)));
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_first_failure_is_reported_at_once_alone);
    RUN_TEST(test_the_first_failure_is_reported_even_at_time_zero);
    RUN_TEST(test_failures_within_the_interval_wait_for_the_next_report);
    RUN_TEST(test_a_failure_after_a_quiet_spell_is_reported_at_once);
    RUN_TEST(test_a_steady_stream_of_failures_gives_one_report_a_second);
    RUN_TEST(test_init_starts_afresh);
    return UNITY_END();
}
