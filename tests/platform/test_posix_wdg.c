/* SPDX-License-Identifier: MIT */
/*
 * Tests of the hardware watchdog model of the host build (platform/posix/posix_wdg.c) on a clock
 * the test drives: how its thread counts, pass by pass, to the nanosecond. wdg_selftest.c
 * tests the model in FreeRTOS programs on the real clock, where a host's latency hides an
 * error of a pass or less, and where nothing lines up a host stall or the orderly end with
 * one particular pass. Here each of those is placed exactly.
 *
 * No scheduler runs. The model's thread is the real one, started by plat_wdg_start(); the
 * test is the task that kicks. The program is linked with three wraps (CMakeLists.txt):
 *  - posix_monotonic_ns(): every reading of the clock in posix_wdg.c returns the test's time,
 *    the time stamps of the start and of each kick included;
 *  - clock_nanosleep(): the model's thread waits there until the test lets one pass run, after
 *    the test has set the time that pass reads. The test sees each sleep begin, so it knows
 *    when a pass has ended, and what time the thread asked to sleep until;
 *  - plat_reset(): the model's expiry is recorded with its reason, and the thread ends there
 *    (pthread_exit) instead of the process.
 * The verdicts depend on nothing the host does: every wait of the test is "until it has
 * happened, at most WAIT_MS", and only a failing test ever waits that long.
 *
 * The model is started once per process (plat_wdg_start() refuses a second start), so each
 * test runs in a child process of its own and asserts its exit status. A check that fails in
 * the child says which on stderr and ends the child with status 1.
 */
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "plat_wdg.h"
#include "platform.h"
#include "posix_platform.h"
#include "unity.h"

#define MS      1000000ULL    /* ns */
#define T0_NS   5000000000ULL /* the time of the start: not 0, as CLOCK_MONOTONIC is not */
#define WAIT_MS 10000U        /* only a failing test ever waits this long */

/* posix_wdg.c's limit: a longer gap between two passes is a host stall counted as this much. */
#define GAP_MAX_NS (50U * MS)

/* ------------------------------------------------------------------- the clock of the test */

uint64_t __real_posix_monotonic_ns(void);
uint64_t __wrap_posix_monotonic_ns(void);
int __real_clock_nanosleep(clockid_t clock, int flags, const struct timespec *request,
                           struct timespec *remain);
int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *request,
                           struct timespec *remain);
_Noreturn void __wrap_plat_reset(plat_reset_reason_t reason);

/* All of it under s_lock: the model's thread and the test hand the passes to each other. */
static pthread_mutex_t s_lock = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t s_changed = PTHREAD_COND_INITIALIZER;
static uint64_t s_now_ns;   /* what posix_monotonic_ns() returns */
static uint64_t s_sleeps;   /* sleeps the model's thread has begun */
static uint64_t s_released; /* sleeps the test has let end */
static bool s_free;         /* every sleep ends at once: the test is done with the passes */
static uint64_t s_asked_ns; /* the time the latest sleep asked for, absolute */
static uint64_t s_unusual;  /* sleeps not absolute on CLOCK_MONOTONIC */
static bool s_reset;        /* plat_reset() was called */
static plat_reset_reason_t s_reset_reason;

uint64_t __wrap_posix_monotonic_ns(void)
{
    (void)pthread_mutex_lock(&s_lock);
    const uint64_t now_ns = s_now_ns;
    (void)pthread_mutex_unlock(&s_lock);

    return now_ns;
}

/* Only the model's thread sleeps in this program; anything else would be a defect of the test,
 * and gets the real sleep. */
int __wrap_clock_nanosleep(clockid_t clock, int flags, const struct timespec *request,
                           struct timespec *remain)
{
    if (!posix_on_external_thread()) {
        return __real_clock_nanosleep(clock, flags, request, remain);
    }

    (void)pthread_mutex_lock(&s_lock);
    s_asked_ns = ((uint64_t)request->tv_sec * 1000000000ULL) + (uint64_t)request->tv_nsec;

    if ((clock != CLOCK_MONOTONIC) || (flags != TIMER_ABSTIME)) {
        s_unusual++;
    }

    s_sleeps++;
    (void)pthread_cond_broadcast(&s_changed);

    const uint64_t mine = s_sleeps;

    while (!s_free && (s_released < mine)) {
        (void)pthread_cond_wait(&s_changed, &s_lock);
    }

    (void)pthread_mutex_unlock(&s_lock);
    return 0;
}

/* The model's expiry. Called from any other thread, plat_reset() is a defect of the test (an
 * assertion of the kernel, say): the child ends with a status that no test expects. */
_Noreturn void __wrap_plat_reset(plat_reset_reason_t reason)
{
    if (!posix_on_external_thread()) {
        (void)fprintf(stderr, "plat_reset(%d) outside the watchdog model's thread\n", (int)reason);
        _exit(3);
    }

    (void)pthread_mutex_lock(&s_lock);
    s_reset = true;
    s_reset_reason = reason;
    (void)pthread_cond_broadcast(&s_changed);
    (void)pthread_mutex_unlock(&s_lock);
    pthread_exit(NULL);
}

/* The model's thread is in a sleep the test has not let end yet, or has reset. */
static bool model_waits(void)
{
    return (s_sleeps > s_released) || s_reset;
}

/* Wait on s_changed, s_lock held, until model_waits(), at most WAIT_MS. */
static bool wait_for_model(void)
{
    struct timespec deadline;
    int waited = 0;

    (void)clock_gettime(CLOCK_REALTIME, &deadline);
    deadline.tv_sec += (time_t)(WAIT_MS / 1000U);

    while (!model_waits() && (waited == 0)) {
        waited = pthread_cond_timedwait(&s_changed, &s_lock, &deadline);
    }

    return model_waits();
}

/* -------------------------------------------------------------------- checks in the child */

/* A check in the child: if it failed, say which and end the child with status 1. */
static void require(bool ok, const char *what)
{
    if (!ok) {
        (void)fprintf(stderr, "failed: %s\n", what);
        _exit(1);
    }
}

static posix_wdg_stats_t stats(void)
{
    posix_wdg_stats_t s;

    posix_wdg_get_stats(&s);
    return s;
}

static void set_time(uint64_t now_ns)
{
    (void)pthread_mutex_lock(&s_lock);
    s_now_ns = now_ns;
    (void)pthread_mutex_unlock(&s_lock);
}

/* Wait until the model's thread has begun its next sleep: from then on, until the test lets
 * that sleep end, the thread reads nothing, and the test may set the time and kick. */
static void wait_for_sleep(void)
{
    (void)pthread_mutex_lock(&s_lock);
    require(wait_for_model(), "the model's thread never began its sleep");
    require(!s_reset, "the model reset before the pass the test released");
    (void)pthread_mutex_unlock(&s_lock);
}

/* Let the model's next pass run at `now_ns`, once its thread has begun the sleep before it. */
static void release_at(uint64_t now_ns)
{
    wait_for_sleep();
    (void)pthread_mutex_lock(&s_lock);
    s_now_ns = now_ns;
    s_released++;
    (void)pthread_cond_broadcast(&s_changed);
    (void)pthread_mutex_unlock(&s_lock);
}

/* One pass at `now_ns`, to its end: true if the model reset in it, false if its thread went on
 * to its next sleep. */
static bool pass_at(uint64_t now_ns)
{
    release_at(now_ns);
    (void)pthread_mutex_lock(&s_lock);
    require(wait_for_model(), "the pass neither ended nor reset");
    const bool reset = s_reset;
    const plat_reset_reason_t reason = s_reset_reason;
    (void)pthread_mutex_unlock(&s_lock);

    require(!reset || (reason == PLAT_RESET_WATCHDOG), "the model reset with another reason");
    return reset;
}

/* A kick at `now_ns`, while the model's thread sleeps. */
static void kick_at(uint64_t now_ns)
{
    wait_for_sleep();
    set_time(now_ns);
    plat_wdg_kick();
}

/* The passes at `from_ns`, `from_ns` + 1 ms, ... `to_ns`, none of which may reset. */
static void passes_without_reset(uint64_t from_ns, uint64_t to_ns, const char *what)
{
    for (uint64_t t = from_ns; t <= to_ns; t += MS) {
        require(!pass_at(t), what);
    }
}

/* Start the watchdog at T0_NS. */
static void start(uint32_t timeout_ms)
{
    set_time(T0_NS);
    require(plat_wdg_start(timeout_ms), "plat_wdg_start() refused");
}

/* --------------------------------------------------------------------------- the scenarios */

/* The shortest timeout plat_wdg.h allows is accepted as a first start, and runs out after it:
 * not in the pass half a millisecond after the start, in the one a millisecond after it. */
static void shortest_timeout(void)
{
    start(PLAT_WDG_TIMEOUT_MIN_MS);
    require(stats().started && (stats().timeout_ms == PLAT_WDG_TIMEOUT_MIN_MS),
            "the start's statistics");
    require(!pass_at(T0_NS + (MS / 2U)), "a reset half a millisecond after the start");
    require(pass_at(T0_NS + MS), "no reset a millisecond after the start");
    require(stats().longest_unkicked_ns == MS, "the count at the reset is not 1 ms");
}

/* A pass that sees a new kick counts from the kick's own time stamp, not from the pass before
 * it: a kick 0.3 ms after the start is 0.7 ms old at the first pass. The reset then comes in
 * the first pass at least the timeout after the kick (10.7 ms after it), and not in the one
 * before (9.7 ms): counting the whole pass in which the kick came would reset there, early. */
static void kick_restarts_count(void)
{
    start(10U);
    kick_at(T0_NS + (3U * MS / 10U));
    require(!pass_at(T0_NS + MS), "a reset in the pass after the kick");
    require(stats().longest_unkicked_ns == (7U * MS / 10U),
            "the pass after the kick did not count 0.7 ms");
    passes_without_reset(T0_NS + (2U * MS), T0_NS + (10U * MS),
                         "a reset less than the timeout after the kick");
    require(stats().longest_unkicked_ns == (97U * MS / 10U), "the count 9.7 ms after the kick");
    require(pass_at(T0_NS + (11U * MS)), "no reset 10.7 ms after the kick");
    require(stats().longest_unkicked_ns == (107U * MS / 10U), "the count at the reset");
    require(stats().kicks == 1U, "the kicks");
}

/* A host stall right after a kick counts as the limit only, as every stall does: the pass
 * after it sees the kick, which is then 1.5 s old, and counts 50 ms, not 1.5 s (which would
 * reset at once with a timeout of 100 ms). The reset then comes when the passes after the
 * stall have added the other 50 ms. */
static void stall_after_kick(void)
{
    const uint64_t stall_ns = 1500U * MS;
    const uint64_t after_ns = T0_NS + MS + stall_ns;

    start(100U);
    require(!pass_at(T0_NS + MS), "a reset 1 ms after the start");
    kick_at(T0_NS + MS + (3U * MS / 10U));
    require(!pass_at(after_ns), "a reset after a stall that followed a kick");
    require(stats().longest_unkicked_ns == GAP_MAX_NS,
            "the stall after the kick not counted as 50 ms");
    require((stats().gaps == 1U) && (stats().longest_gap_ns == stall_ns), "the stall's figures");
    require(!pass_at(after_ns + (49U * MS)), "a reset 99 ms counted after the kick");
    require(pass_at(after_ns + (50U * MS)), "no reset 100 ms counted after the kick");
    require(stats().longest_unkicked_ns == (100U * MS), "the count at the reset");
}

/* Gaps between passes: one of exactly the limit is no stall and counts in full; longer ones
 * are stalls, each counted in `gaps` and as the limit, and the longest is kept. Each sleep asks
 * for an absolute time on CLOCK_MONOTONIC, a millisecond after the pass before it. */
static void stalls_counted(void)
{
    start(1000U);
    require(!pass_at(T0_NS + MS), "a reset 1 ms after the start");
    require(!pass_at(T0_NS + MS + GAP_MAX_NS), "a reset after a gap of 50 ms");
    require((stats().gaps == 0U) && (stats().longest_gap_ns == 0U),
            "a gap of exactly the limit counted as a stall");
    require(stats().longest_unkicked_ns == (51U * MS),
            "a gap of exactly the limit not counted in full");
    (void)pthread_mutex_lock(&s_lock);
    const uint64_t asked_ns = s_asked_ns;
    (void)pthread_mutex_unlock(&s_lock);
    require(asked_ns == (T0_NS + (52U * MS)), "the sleep is not until 1 ms after the pass");

    require(!pass_at(T0_NS + (251U * MS)), "a reset after a stall of 200 ms");
    require((stats().gaps == 1U) && (stats().longest_gap_ns == (200U * MS)),
            "the stall of 200 ms not counted");
    require(!pass_at(T0_NS + (351U * MS)), "a reset after a stall of 100 ms");
    require((stats().gaps == 2U) && (stats().longest_gap_ns == (200U * MS)),
            "the stall of 100 ms not counted, or taken for the longest");
    require(stats().longest_unkicked_ns == (151U * MS), "a stall not counted as 50 ms");

    (void)pthread_mutex_lock(&s_lock);
    const uint64_t unusual = s_unusual;
    (void)pthread_mutex_unlock(&s_lock);
    require(unusual == 0U, "a sleep not absolute on CLOCK_MONOTONIC");
}

/* The orderly end (posix_wdg_stop(), from plat_end_scheduler()) while the model's thread
 * sleeps, before the pass in which the count reaches the timeout: that pass counts to the
 * timeout and then lets the end through, without a reset, and the thread ends without another
 * sleep. */
static void stop_at_expiry(void)
{
    start(10U);
    passes_without_reset(T0_NS + MS, T0_NS + (9U * MS), "a reset before the timeout");
    posix_wdg_stop();
    release_at(T0_NS + (10U * MS));

    /* Any sleep after the stop would end at once, so the join cannot wait for the test. */
    (void)pthread_mutex_lock(&s_lock);
    s_free = true;
    (void)pthread_cond_broadcast(&s_changed);
    (void)pthread_mutex_unlock(&s_lock);
    posix_wdg_shutdown();

    (void)pthread_mutex_lock(&s_lock);
    const bool reset = s_reset;
    const bool slept_again = (s_sleeps > s_released);
    (void)pthread_mutex_unlock(&s_lock);

    require(!reset, "a reset after the orderly end");
    require(stats().longest_unkicked_ns == (10U * MS),
            "the last pass did not count to the timeout");
    require(!slept_again, "the model's thread went on after the orderly end");
}

/* ------------------------------------------------------------------------------ the tests */

void setUp(void)
{
}

void tearDown(void)
{
}

/* Run `scenario` in a child process: it ends with status 0 if every check passed. */
static void run_in_child(void (*scenario)(void))
{
    int status = -1;

    (void)fflush(NULL);
    const pid_t pid = fork();

    TEST_ASSERT_TRUE(pid >= 0);

    if (pid == 0) {
        scenario();
        _exit(0);
    }

    TEST_ASSERT_EQUAL_INT(pid, waitpid(pid, &status, 0));
    TEST_ASSERT_TRUE_MESSAGE(WIFEXITED(status), "the child ended by a signal");
    TEST_ASSERT_EQUAL_INT_MESSAGE(0, WEXITSTATUS(status), "a check failed: see the child's stderr");
}

static void test_the_shortest_timeout_is_accepted_and_runs_out_after_it(void)
{
    run_in_child(shortest_timeout);
}

static void test_a_kick_restarts_the_count_at_its_own_time_stamp(void)
{
    run_in_child(kick_restarts_count);
}

static void test_a_stall_after_a_kick_counts_as_the_limit_only(void)
{
    run_in_child(stall_after_kick);
}

static void test_stalls_are_counted_and_counted_as_the_limit(void)
{
    run_in_child(stalls_counted);
}

static void test_the_orderly_end_lets_a_count_at_the_timeout_through(void)
{
    run_in_child(stop_at_expiry);
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_the_shortest_timeout_is_accepted_and_runs_out_after_it);
    RUN_TEST(test_a_kick_restarts_the_count_at_its_own_time_stamp);
    RUN_TEST(test_a_stall_after_a_kick_counts_as_the_limit_only);
    RUN_TEST(test_stalls_are_counted_and_counted_as_the_limit);
    RUN_TEST(test_the_orderly_end_lets_a_count_at_the_timeout_through);
    return UNITY_END();
}
