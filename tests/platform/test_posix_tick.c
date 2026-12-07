/* SPDX-License-Identifier: MIT */
/*
 * Tests of posix_tick.c's wrapper of the port's usleep() itself: what it does with the plan's
 * steps (posix_tick_plan.h, whose decisions test_posix_tick_plan.c tests). The order in which it
 * reads the clock and the count, the deadlines it sleeps to, the spacing of a catch-up, the
 * give-backs and dropped ticks it counts, the grid it publishes to posix_tick_due_ns() and the
 * trace when ticks are given up, the timer slack of the tick thread, and posix_tick_check_active()
 * on a tick the wrapper never saw.
 *
 * THE TEST PLAYS THE PORT AND THE KERNEL. The test's thread gives itself the name of the port's
 * tick thread and calls usleep() as the port does after each raise; between the calls it takes
 * ticks (posix_tick_taken(), the tick hook's call) as the kernel would. The program is linked
 * with --wrap=usleep, as every program of the platform is, and with --wrap=posix_monotonic_ns,
 * --wrap=clock_nanosleep, --wrap=nanosleep and --wrap=posix_trace_tick_base (CMakeLists.txt).
 * For the tick thread of a case, the clock is the test's own: the wrapper's sleep to an
 * absolute deadline returns at once with the clock moved to the deadline, where the kernel may
 * take ticks the test planned, and the sleep of a catch-up moves the clock on by its length. A
 * planned clock read can also let the kernel take ticks and move the clock, as a host that
 * preempts the tick thread while it reads the clock would. Every base the wrapper publishes for
 * the trace is recorded. No real time passes and no verdict depends on the host's timing.
 *
 * ONE PROCESS A CASE. The wrapper keeps the plan, and whether its caller is the tick thread, per
 * thread; the count of ticks taken, the statistics and the grid belong to the process. Each case
 * therefore runs in a child process of its own, which reports a failed check on stderr and with
 * status 1. The parent reads both.
 */
#include <errno.h>
#include <inttypes.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#include "posix_platform.h"
#include "posix_tick_plan.h"
#include "unity.h"

#define PERIOD_US 1000U
#define PERIOD_NS ((uint64_t)PERIOD_US * 1000ULL)
#define T0_NS     1000000000ULL /* the test's clock at the port's first raise */

/* The name the port gives its tick thread (port.c), which the wrapper looks for. */
#define TICK_THREAD_NAME "Scheduler timer"

/* The kernel's default timer slack, which a thread starts with unless it inherits another. */
#define DEFAULT_SLACK_NS 50000UL

#define MAX_SLEEPS   8U
#define MAX_BASES    8U
#define REPORT_BYTES 1024U

/* What the wrapper did in one call of the port's usleep(), on the test's clock. */
typedef struct {
    uint64_t deadlines_ns[MAX_SLEEPS]; /* the absolute deadlines it slept to, in order */
    unsigned sleeps;
    long slack_ns;                  /* the thread's timer slack at its last sleep to a deadline */
    uint64_t pauses_ns[MAX_SLEEPS]; /* its relative sleeps (nanosleep()), in order */
    unsigned pauses;
} call_t;

/* A base the wrapper published for the trace (posix_trace_tick_base()). */
typedef struct {
    uint64_t base_ns;
    uint64_t first_tick;
    uint32_t period_ns;
} base_record_t;

/* The test's clock and kernel. Only a case's child process uses them, from its one thread. */
static _Thread_local bool t_tick_thread; /* this thread plays the port's tick thread */
static uint64_t s_now_ns;
static uint64_t s_taken; /* ticks the kernel has taken (calls of posix_tick_taken()) */
static call_t s_call;
static uint32_t s_takes_at_deadline[MAX_SLEEPS]; /* per sleep of the next call */
static bool s_read_planned;                      /* the next clock read lets the kernel run */
static uint32_t s_read_takes;
static uint64_t s_read_returns_ns;
static base_record_t s_bases[MAX_BASES];
static unsigned s_base_count;

/* ------------------------------------------------------------------ checks in the child */

/* Ends the case: `what` was `actual`, where `wanted` ("expected", "at most", ...) `bound`. */
static _Noreturn void fail_case(const char *what, const char *wanted, uint64_t bound,
                                uint64_t actual)
{
    (void)fprintf(stderr, "%s: %s %" PRIu64 ", was %" PRIu64 "\n", what, wanted, bound, actual);
    _exit(EXIT_FAILURE);
}

static void expect_u64(const char *what, uint64_t expected, uint64_t actual)
{
    if (expected != actual) {
        fail_case(what, "expected", expected, actual);
    }
}

/* ------------------------------------------------------- the test's clock, sleeps and trace */

uint64_t __real_posix_monotonic_ns(void);
uint64_t __wrap_posix_monotonic_ns(void);
int __real_clock_nanosleep(clockid_t clock_id, int flags, const struct timespec *request,
                           struct timespec *remain);
int __wrap_clock_nanosleep(clockid_t clock_id, int flags, const struct timespec *request,
                           struct timespec *remain);
int __real_nanosleep(const struct timespec *request, struct timespec *remain);
int __wrap_nanosleep(const struct timespec *request, struct timespec *remain);
void __wrap_posix_trace_tick_base(uint64_t base_ns, uint64_t first_tick, uint32_t period_ns);

/* The kernel takes `ticks` tick interrupts. */
static void take(uint32_t ticks)
{
    for (uint32_t i = 0U; i < ticks; i++) {
        posix_tick_taken();
        s_taken++;
    }
}

static uint64_t timespec_ns(const struct timespec *ts)
{
    return ((uint64_t)ts->tv_sec * 1000000000ULL) + (uint64_t)ts->tv_nsec;
}

uint64_t __wrap_posix_monotonic_ns(void)
{
    if (!t_tick_thread) {
        return __real_posix_monotonic_ns();
    }

    if (s_read_planned) {
        s_read_planned = false;
        take(s_read_takes);
        s_now_ns = s_read_returns_ns;
    }

    return s_now_ns;
}

int __wrap_clock_nanosleep(clockid_t clock_id, int flags, const struct timespec *request,
                           struct timespec *remain)
{
    if (!t_tick_thread) {
        return __real_clock_nanosleep(clock_id, flags, request, remain);
    }

    /* The grid is one of CLOCK_MONOTONIC, slept to by absolute deadlines. */
    expect_u64("clock of the sleep to a deadline", (uint64_t)CLOCK_MONOTONIC, (uint64_t)clock_id);
    expect_u64("flags of the sleep to a deadline", (uint64_t)TIMER_ABSTIME, (uint64_t)flags);
    if (s_call.sleeps >= MAX_SLEEPS) {
        fail_case("sleeps to a deadline in one call", "at most", MAX_SLEEPS, s_call.sleeps + 1U);
    }

    const uint64_t deadline_ns = timespec_ns(request);

    s_call.deadlines_ns[s_call.sleeps] = deadline_ns;
    /* A thread can read only its own timer slack; this one is the wrapper's caller. */
    s_call.slack_ns = (long)prctl(PR_GET_TIMERSLACK, 0UL, 0UL, 0UL, 0UL);
    if (deadline_ns > s_now_ns) {
        s_now_ns = deadline_ns;
    }
    take(s_takes_at_deadline[s_call.sleeps]);
    s_call.sleeps++;
    return 0;
}

int __wrap_nanosleep(const struct timespec *request, struct timespec *remain)
{
    if (!t_tick_thread) {
        return __real_nanosleep(request, remain);
    }

    if (s_call.pauses >= MAX_SLEEPS) {
        fail_case("relative sleeps in one call", "at most", MAX_SLEEPS, s_call.pauses + 1U);
    }
    s_call.pauses_ns[s_call.pauses] = timespec_ns(request);
    s_now_ns += s_call.pauses_ns[s_call.pauses];
    s_call.pauses++;
    return 0;
}

/* The trace itself records nothing here (no trace file is open), so it is not called. */
void __wrap_posix_trace_tick_base(uint64_t base_ns, uint64_t first_tick, uint32_t period_ns)
{
    if (s_base_count >= MAX_BASES) {
        fail_case("bases published", "at most", MAX_BASES, s_base_count + 1U);
    }
    s_bases[s_base_count].base_ns = base_ns;
    s_bases[s_base_count].first_tick = first_tick;
    s_bases[s_base_count].period_ns = period_ns;
    s_base_count++;
}

/* --------------------------------------------------------------------- the port's side */

/* The calling thread becomes the port's tick thread on the test's clock, at T0_NS, with the
 * default timer slack whatever it inherited. */
static void become_the_tick_thread(posix_tick_mode_t mode)
{
    posix_tick_configure(mode);
    expect_u64("pthread_setname_np", 0U,
               (uint64_t)pthread_setname_np(pthread_self(), TICK_THREAD_NAME));
    expect_u64("PR_SET_TIMERSLACK", 0U,
               (uint64_t)prctl(PR_SET_TIMERSLACK, DEFAULT_SLACK_NS, 0UL, 0UL, 0UL));
    s_now_ns = T0_NS;
    t_tick_thread = true;
}

/* The ticks due at `when_ns` on the grid the wrapper publishes. */
static uint64_t ticks_due(uint64_t when_ns)
{
    const uint64_t base_ns = posix_tick_due_ns(1U);

    return (when_ns < base_ns) ? 0U : (((when_ns - base_ns) / PERIOD_NS) + 1U);
}

/* One call of the port's usleep() after a raise, with the ticks taken at each deadline that the
 * test planned in s_takes_at_deadline. When it returns, the port raises the next tick at once:
 * a kernel that already holds every tick due would take that one early. */
static void port_sleeps(void)
{
    (void)memset(&s_call, 0, sizeof(s_call));
    (void)usleep(PERIOD_US);
    (void)memset(s_takes_at_deadline, 0, sizeof(s_takes_at_deadline));

    if (s_taken >= ticks_due(s_now_ns)) {
        fail_case("ticks due when the port raises the next tick (the ticks taken + 1)", "at least",
                  s_taken + 1U, ticks_due(s_now_ns));
    }
}

static posix_tick_stats_t tick_stats(void)
{
    posix_tick_stats_t stats;

    posix_tick_get_stats(&stats);
    return stats;
}

static void expect_one_sleep_to(const char *what, uint64_t deadline_ns)
{
    expect_u64(what, 1U, s_call.sleeps);
    expect_u64(what, deadline_ns, s_call.deadlines_ns[0]);
}

/* ------------------------------------------------------------------- one process a case */

typedef void (*case_fn_t)(void);

/* Runs `body` in a child process of its own and returns its exit status (128 + the signal if
 * a signal ended it); what the child wrote to stderr is in `report`, cut to its size. */
static int run_in_child(case_fn_t body, char *report, size_t size)
{
    int fds[2];
    size_t used = 0U;
    int status = 0;

    TEST_ASSERT_EQUAL_INT(0, pipe(fds));
    (void)fflush(stdout);

    const pid_t pid = fork();

    TEST_ASSERT_TRUE(pid >= 0);
    if (pid == 0) {
        (void)close(fds[0]);
        (void)dup2(fds[1], STDERR_FILENO);
        body();
        _exit(EXIT_SUCCESS);
    }

    (void)close(fds[1]);
    /* To the end of the pipe before the wait: a child with more to say than the pipe holds
     * would otherwise never end. */
    for (;;) {
        char chunk[256];
        const ssize_t got = read(fds[0], chunk, sizeof(chunk));

        if ((got < 0) && (errno == EINTR)) {
            continue;
        }
        if (got <= 0) {
            break;
        }

        const size_t room = size - 1U - used;
        const size_t keep = ((size_t)got < room) ? (size_t)got : room;

        (void)memcpy(&report[used], chunk, keep);
        used += keep;
    }
    report[used] = '\0';
    (void)close(fds[0]);

    TEST_ASSERT_EQUAL_INT(pid, waitpid(pid, &status, 0));
    return WIFEXITED(status) ? WEXITSTATUS(status) : (128 + WTERMSIG(status));
}

static void expect_case_passes(case_fn_t body)
{
    char report[REPORT_BYTES];
    const int status = run_in_child(body, report, sizeof(report));

    TEST_ASSERT_EQUAL_INT_MESSAGE(0, status, report);
}

/* ------------------------------------------------------------------------------ the cases */

/* The tick thread is not run for 19 periods while the kernel holds ticks 1 and 2: a lag of 19,
 * beyond POSIX_TICK_MAX_CATCH_UP_TICKS. The plan gives up all of it but the tick just raised
 * (18) and moves its base by as many periods. Tick 2 was taken on the old grid, so the first
 * tick due on the new base is tick 3, due at the time the tick thread ran again. The wrapper has
 * to publish exactly that, to posix_tick_due_ns() and to the trace, which otherwise judge every
 * later tick 18 periods late (no publication) or tick 2 early (a first tick one too low). */
static void stall_beyond_the_limit(void)
{
    become_the_tick_thread(POSIX_TICK_LOCKED);
    take(1U); /* the port's first raise */
    port_sleeps();
    expect_one_sleep_to("first call, to the boundary of tick 2", T0_NS + PERIOD_NS);
    take(1U); /* tick 2, raised there */

    s_now_ns = T0_NS + (20U * PERIOD_NS);
    port_sleeps();

    const uint64_t moved_ns = T0_NS + (18U * PERIOD_NS);

    expect_u64("dropped ticks", 18U, tick_stats().dropped_ticks);
    expect_u64("catch-ups", 0U, tick_stats().catch_ups);
    expect_u64("bases published", 2U, s_base_count);
    expect_u64("first base", T0_NS, s_bases[0].base_ns);
    expect_u64("first tick of the first base", 1U, s_bases[0].first_tick);
    expect_u64("moved base", moved_ns, s_bases[1].base_ns);
    expect_u64("first tick of the moved base", 3U, s_bases[1].first_tick);
    expect_u64("period of the moved base", PERIOD_NS, s_bases[1].period_ns);
    expect_u64("posix_tick_due_ns(3) after the drop", T0_NS + (20U * PERIOD_NS),
               posix_tick_due_ns(3U));
    expect_one_sleep_to("after the drop, to the boundary of tick 4 on the moved base",
                        moved_ns + (3U * PERIOD_NS));
}

static void test_ticks_given_up_move_the_grid_from_the_tick_after_the_ones_taken(void)
{
    expect_case_passes(stall_beyond_the_limit);
}

/* Tick 2 stays pending (late) and is made up; the replacement is raised after the catch-up's
 * spacing, POSIX_TICK_CATCH_UP_SPACING_NS on the clock: raised at once, it could merge with the
 * signal still pending and be lost again. When the late tick is taken after all, the kernel
 * holds one tick too many and the raise at the next boundary is skipped and counted as a
 * give-back; the grid does not move. */
static void made_up_then_taken_late(void)
{
    become_the_tick_thread(POSIX_TICK_LOCKED);
    s_takes_at_deadline[0] = 1U; /* the first raise, taken while the tick thread sleeps */
    port_sleeps();
    expect_one_sleep_to("first call", T0_NS + PERIOD_NS);
    port_sleeps(); /* tick 2 is pending */
    expect_one_sleep_to("second call", T0_NS + (2U * PERIOD_NS));

    port_sleeps(); /* tick 3 is not taken yet either: 1 taken with 3 due */
    expect_u64("catch-ups after a lag of 2", 1U, tick_stats().catch_ups);
    expect_u64("sleeps to a deadline before a catch-up", 0U, s_call.sleeps);
    expect_u64("pauses before a catch-up", 1U, s_call.pauses);
    expect_u64("pause before a catch-up", POSIX_TICK_CATCH_UP_SPACING_NS, s_call.pauses_ns[0]);
    expect_u64("clock when the catch-up is raised",
               T0_NS + (2U * PERIOD_NS) + POSIX_TICK_CATCH_UP_SPACING_NS, s_now_ns);

    take(3U); /* tick 3, the late tick 2 and the replacement: 4 taken with 3 due */
    port_sleeps();
    expect_u64("give-backs", 1U, tick_stats().give_backs);
    expect_u64("catch-ups", 1U, tick_stats().catch_ups);
    expect_u64("dropped ticks", 0U, tick_stats().dropped_ticks);
    expect_u64("sleeps over a give-back", 2U, s_call.sleeps);
    expect_u64("boundary of the tick given back", T0_NS + (3U * PERIOD_NS), s_call.deadlines_ns[0]);
    expect_u64("boundary after the give-back", T0_NS + (4U * PERIOD_NS), s_call.deadlines_ns[1]);
    expect_u64("bases published", 1U, s_base_count);
    expect_u64("posix_tick_due_ns(5)", T0_NS + (4U * PERIOD_NS), posix_tick_due_ns(5U));
}

static void test_a_catch_up_is_spaced_and_a_tick_made_up_too_many_is_counted_as_given_back(void)
{
    expect_case_passes(made_up_then_taken_late);
}

/* The wrapper reads the clock before the count. Here the host lets the kernel run while the
 * tick thread reads the clock: it takes the late tick 2 and tick 4, and the read returns
 * 4.2 periods after T0. With the count read after the clock, the wrapper sees 5 ticks taken
 * with 5 due, on time. A count read before the clock would be 3 of 5 and make a tick up that is
 * not missing, and the port's raise would then put the kernel one tick ahead of the clock. */
static void taken_while_the_clock_is_read(void)
{
    become_the_tick_thread(POSIX_TICK_LOCKED);
    take(1U);
    port_sleeps();
    port_sleeps(); /* tick 2 is pending */
    port_sleeps(); /* 1 taken with 3 due: a catch-up */
    expect_u64("catch-ups after a lag of 2", 1U, tick_stats().catch_ups);
    take(2U); /* tick 3 and the replacement */
    port_sleeps();
    expect_one_sleep_to("call on time", T0_NS + (3U * PERIOD_NS));

    s_read_planned = true;
    s_read_takes = 2U;
    s_read_returns_ns = T0_NS + (4U * PERIOD_NS) + (PERIOD_NS / 5U);
    port_sleeps();
    expect_u64("catch-ups after ticks taken while the clock was read", 1U, tick_stats().catch_ups);
    expect_u64("pauses", 0U, s_call.pauses);
    expect_one_sleep_to("call after the clock read", T0_NS + (5U * PERIOD_NS));
}

static void test_ticks_taken_while_the_clock_is_read_are_in_the_count(void)
{
    expect_case_passes(taken_while_the_clock_is_read);
}

/* In locked mode the tick thread sleeps with a timer slack of 1 ns: the default 50 us would be
 * added to every wake-up, and with it to every raise. */
static void locked_slack(void)
{
    become_the_tick_thread(POSIX_TICK_LOCKED);
    take(1U);
    port_sleeps();
    expect_one_sleep_to("first call", T0_NS + PERIOD_NS);
    expect_u64("timer slack of the tick thread at its sleep", 1U, (uint64_t)s_call.slack_ns);
}

static void test_the_locked_tick_thread_sleeps_with_a_timer_slack_of_1_ns(void)
{
    expect_case_passes(locked_slack);
}

/* Stock mode is the port as it comes, the baseline of the measurements: the wrapper only counts
 * the raise and sleeps the port's relative sleep (1 ms of real time here), with the slack left
 * as it was, and keeps no grid. */
static void stock_slack(void)
{
    become_the_tick_thread(POSIX_TICK_STOCK);
    take(1U);
    (void)memset(&s_call, 0, sizeof(s_call));
    (void)usleep(PERIOD_US);
    expect_u64("timer slack of the tick thread", DEFAULT_SLACK_NS,
               (uint64_t)prctl(PR_GET_TIMERSLACK, 0UL, 0UL, 0UL, 0UL));
    expect_u64("sleeps to a deadline", 0U, s_call.sleeps);
    expect_u64("tick signals sent", 1U, tick_stats().signals_sent);
    expect_u64("posix_tick_due_ns(1)", 0U, posix_tick_due_ns(1U));
    expect_u64("bases published", 0U, s_base_count);
}

static void test_the_stock_tick_thread_keeps_its_timer_slack_and_no_grid(void)
{
    expect_case_passes(stock_slack);
}

/* A program whose tick the wrapper never saw (linked without -Wl,--wrap=usleep, or a port that
 * makes its tick another way) would report the stock port's timing as the locked tick's: the
 * check ends it as a failed assertion would, with the reason on stderr. */
static void check_without_the_tick_thread(void)
{
    posix_tick_check_active();
    (void)fprintf(stderr, "posix_tick_check_active() returned\n");
    _exit(EXIT_FAILURE);
}

static void test_a_tick_the_wrapper_never_saw_ends_the_run_as_a_failed_assertion(void)
{
    char report[REPORT_BYTES];
    const int status = run_in_child(check_without_the_tick_thread, report, sizeof(report));

    TEST_ASSERT_EQUAL_INT_MESSAGE(PLAT_RESET_ASSERT, status, report);
    TEST_ASSERT_EQUAL_STRING("FATAL the tick wrapper is not active "
                             "(link with -Wl,--wrap=usleep)\n",
                             report);
}

static void check_after_the_tick_thread(void)
{
    become_the_tick_thread(POSIX_TICK_LOCKED);
    take(1U);
    port_sleeps();
    expect_u64("tick thread seen", 1U, tick_stats().tick_thread_seen ? 1U : 0U);
    posix_tick_check_active();
}

static void test_a_tick_the_wrapper_has_seen_passes_the_check(void)
{
    expect_case_passes(check_after_the_tick_thread);
}

void setUp(void)
{
}

void tearDown(void)
{
}

int main(void)
{
    UNITY_BEGIN();
    RUN_TEST(test_ticks_given_up_move_the_grid_from_the_tick_after_the_ones_taken);
    RUN_TEST(test_a_catch_up_is_spaced_and_a_tick_made_up_too_many_is_counted_as_given_back);
    RUN_TEST(test_ticks_taken_while_the_clock_is_read_are_in_the_count);
    RUN_TEST(test_the_locked_tick_thread_sleeps_with_a_timer_slack_of_1_ns);
    RUN_TEST(test_the_stock_tick_thread_keeps_its_timer_slack_and_no_grid);
    RUN_TEST(test_a_tick_the_wrapper_never_saw_ends_the_run_as_a_failed_assertion);
    RUN_TEST(test_a_tick_the_wrapper_has_seen_passes_the_check);
    return UNITY_END();
}
