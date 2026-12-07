/* SPDX-License-Identifier: MIT */
/*
 * Tests of the planted jobs of the host build (platform/posix/posix_job.c): the replies of the
 * "process." commands, and a pass that does not end while "process.hang" is on or spin, played
 * by a thread of the test as the processing task would make it; the replies of the "health."
 * commands and the health task's question while "health.hold" is on or off. The system tests
 * (tests/system/test_faults.py) plant both in the running node.
 */
#include <arpa/inet.h>
#include <netinet/in.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#include "posix_job.h"
#include "posix_sim.h"
#include "unity.h"

static int s_client = -1;
static uint16_t s_port;
static char s_error[160];

/* One request, served by this thread, and its reply; "<no reply>" if none came. */
static const char *exchange(const char *request)
{
    static char reply[2U * POSIX_SIM_MAX_DATAGRAM];
    struct sockaddr_in to;
    struct pollfd fd = {.fd = s_client, .events = POLLIN, .revents = 0};

    (void)memset(&to, 0, sizeof(to));
    to.sin_family = AF_INET;
    to.sin_port = htons(s_port);
    to.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    TEST_ASSERT_EQUAL_INT((int)strlen(request),
                          (int)sendto(s_client, request, strlen(request), 0,
                                      (const struct sockaddr *)&to, sizeof(to)));
    posix_sim_service();
    (void)strcpy(reply, "<no reply>");

    if (poll(&fd, 1U, 200) > 0) {
        const ssize_t n = recv(s_client, reply, sizeof(reply) - 1U, 0);

        if (n >= 0) {
            reply[n] = '\0';
        }
    }

    return reply;
}

/* A reply of `expected` followed by " t_ns=<number>". */
static void expect_timed_ok(const char *request, const char *expected)
{
    const char *reply = exchange(request);
    const size_t length = strlen(expected);

    TEST_ASSERT_EQUAL_STRING_LEN_MESSAGE(expected, reply, length, request);
    TEST_ASSERT_EQUAL_STRING_LEN_MESSAGE(" t_ns=", &reply[length], 6U, request);
}

/* ---------------------------------------------------------------------------- the pass */

static atomic_bool s_done;
static atomic_uint s_waits; /* calls of the wait function of "process.hang on" */
static pthread_t s_thread;  /* the thread of the pass, while s_live */
static bool s_live;

static void counting_wait(void)
{
    const struct timespec pause = {0, 1000000L};

    (void)atomic_fetch_add(&s_waits, 1U);
    (void)nanosleep(&pause, NULL);
}

static void *one_pass(void *arg)
{
    (void)arg;
    posix_job_end();
    atomic_store(&s_done, true);
    return NULL;
}

/* Wait up to 5 s for `flag`, so that a defect fails the test instead of hanging it. */
static bool eventually(atomic_bool *flag)
{
    const struct timespec pause = {0, 1000000L};

    for (uint32_t i = 0U; (i < 5000U) && !atomic_load(flag); i++) {
        (void)nanosleep(&pause, NULL);
    }

    return atomic_load(flag);
}

void setUp(void)
{
    posix_job_start();
    posix_job_set_wait(counting_wait);
    atomic_store(&s_waits, 0U);
    atomic_store(&s_done, false);
}

/* A test that failed while its pass was held leaves the thread behind: end the hang and join
 * it here, so that it does not end during a later test and spoil that test's counts. */
void tearDown(void)
{
    if (s_live) {
        posix_job_start();

        if (eventually(&s_done)) {
            (void)pthread_join(s_thread, NULL);
        }

        s_live = false;
    }
}

/* Wait up to 5 s for the pass to reach the hang, so that the checks that follow see it held
 * however late a loaded host runs the thread. */
static void wait_until_hung(void)
{
    const struct timespec pause = {0, 1000000L};
    const char *reply = exchange("h1 process.status");

    for (uint32_t i = 0U; (i < 5000U) && (strstr(reply, " hung=1 ") == NULL); i++) {
        (void)nanosleep(&pause, NULL);
        reply = exchange("h1 process.status");
    }

    TEST_ASSERT_NOT_NULL_MESSAGE(strstr(reply, " hung=1 "), "the pass is held");
}

static void test_a_pass_without_a_hang_ends_at_once_and_is_counted(void)
{
    TEST_ASSERT_EQUAL_STRING("a1 ok hang=off hung=0 passes=0", exchange("a1 process.status"));
    posix_job_end();
    posix_job_end();
    TEST_ASSERT_EQUAL_STRING("a2 ok hang=off hung=0 passes=2", exchange("a2 process.status"));
    TEST_ASSERT_EQUAL_UINT32(0U, atomic_load(&s_waits));
}

/* "on" and "spin": a pass that ends while the job hangs does not end until "off"; "on" waits
 * through the wait function, "spin" never calls it. */
static void hang_holds_the_pass(const char *mode, bool calls_wait)
{
    const struct timespec settle = {0, 30000000L};
    char request[48];
    char expected[64];

    (void)snprintf(request, sizeof(request), "b1 process.hang %s", mode);
    (void)snprintf(expected, sizeof(expected), "b1 ok hang=%s", mode);
    expect_timed_ok(request, expected);
    TEST_ASSERT_EQUAL_INT(0, pthread_create(&s_thread, NULL, one_pass, NULL));
    s_live = true;
    wait_until_hung();

    /* Held: the pass has not ended 30 ms later. */
    (void)nanosleep(&settle, NULL);
    TEST_ASSERT_FALSE_MESSAGE(atomic_load(&s_done), "the pass ended during the hang");
    (void)snprintf(expected, sizeof(expected), "b2 ok hang=%s hung=1 passes=1", mode);
    TEST_ASSERT_EQUAL_STRING(expected, exchange("b2 process.status"));

    if (calls_wait) {
        TEST_ASSERT_GREATER_THAN_UINT32(0U, atomic_load(&s_waits));
    } else {
        TEST_ASSERT_EQUAL_UINT32(0U, atomic_load(&s_waits));
    }

    expect_timed_ok("b3 process.hang off", "b3 ok hang=off");

    if (!eventually(&s_done)) {
        TEST_FAIL_MESSAGE("the pass did not end after the hang ended");
    }

    s_live = false;
    TEST_ASSERT_EQUAL_INT(0, pthread_join(s_thread, NULL));
    posix_job_end();
    TEST_ASSERT_EQUAL_STRING("b4 ok hang=off hung=1 passes=2", exchange("b4 process.status"));
}

static void test_a_blocking_hang_holds_the_pass_through_the_wait_function(void)
{
    hang_holds_the_pass("on", true);
}

static void test_a_spinning_hang_holds_the_pass_without_the_wait_function(void)
{
    hang_holds_the_pass("spin", false);
}

static void test_a_wrong_command_is_refused_and_changes_nothing(void)
{
    TEST_ASSERT_EQUAL_STRING("c1 err usage: process.hang on|spin|off", exchange("c1 process.hang"));
    TEST_ASSERT_EQUAL_STRING("c2 err usage: process.hang on|spin|off",
                             exchange("c2 process.hang ON"));
    TEST_ASSERT_EQUAL_STRING("c3 err usage: process.hang on|spin|off",
                             exchange("c3 process.hang on off"));
    TEST_ASSERT_EQUAL_STRING("c4 err usage: process.hang on|spin|off",
                             exchange("c4 process.hang spinnnnnnnnnnnnnnnnnnnnnnn"));
    TEST_ASSERT_EQUAL_STRING("c5 err usage: process.status", exchange("c5 process.status now"));
    TEST_ASSERT_EQUAL_STRING("c6 err unknown command 'process.stall'",
                             exchange("c6 process.stall 5"));
    TEST_ASSERT_EQUAL_STRING("c7 ok hang=off hung=0 passes=0", exchange("c7 process.status"));
    /* Spaces around the mode are no part of it. */
    expect_timed_ok("c8 process.hang  spin ", "c8 ok hang=spin");
    expect_timed_ok("c9 process.hang off", "c9 ok hang=off");
}

/* ------------------------------------------------------------------- the held verdicts */

/* The health task's question, asked by this thread as the health task would ask it once per
 * period: false and counted without a hold, true and counted as held from "on" to "off". */
static void test_the_verdicts_are_held_from_on_to_off_and_every_period_is_counted(void)
{
    TEST_ASSERT_EQUAL_STRING("d1 ok hold=off held=0 periods=0", exchange("d1 health.status"));
    TEST_ASSERT_FALSE(posix_job_verdicts_held());
    expect_timed_ok("d2 health.hold on", "d2 ok hold=on");
    TEST_ASSERT_TRUE(posix_job_verdicts_held());
    TEST_ASSERT_TRUE(posix_job_verdicts_held());
    TEST_ASSERT_EQUAL_STRING("d3 ok hold=on held=2 periods=3", exchange("d3 health.status"));
    expect_timed_ok("d4 health.hold off", "d4 ok hold=off");
    TEST_ASSERT_FALSE(posix_job_verdicts_held());
    TEST_ASSERT_EQUAL_STRING("d5 ok hold=off held=2 periods=4", exchange("d5 health.status"));
    /* The hold is not a hang: a pass of the processing task ends at once. */
    expect_timed_ok("d6 health.hold on", "d6 ok hold=on");
    posix_job_end();
    TEST_ASSERT_EQUAL_STRING("d7 ok hang=off hung=0 passes=1", exchange("d7 process.status"));
    /* A start forgets the hold and the counts. */
    posix_job_start();
    TEST_ASSERT_FALSE(posix_job_verdicts_held());
    TEST_ASSERT_EQUAL_STRING("d8 ok hold=off held=0 periods=1", exchange("d8 health.status"));
}

static void test_a_wrong_health_command_is_refused_and_changes_nothing(void)
{
    TEST_ASSERT_EQUAL_STRING("e1 err usage: health.hold on|off", exchange("e1 health.hold"));
    TEST_ASSERT_EQUAL_STRING("e2 err usage: health.hold on|off", exchange("e2 health.hold ON"));
    TEST_ASSERT_EQUAL_STRING("e3 err usage: health.hold on|off", exchange("e3 health.hold on off"));
    TEST_ASSERT_EQUAL_STRING("e4 err usage: health.hold on|off", exchange("e4 health.hold spin"));
    TEST_ASSERT_EQUAL_STRING("e5 err usage: health.hold on|off",
                             exchange("e5 health.hold offfffffffffffffffffff"));
    TEST_ASSERT_EQUAL_STRING("e6 err usage: health.status", exchange("e6 health.status now"));
    TEST_ASSERT_EQUAL_STRING("e7 err unknown command 'health.stall'",
                             exchange("e7 health.stall 5"));
    TEST_ASSERT_FALSE(posix_job_verdicts_held());
    TEST_ASSERT_EQUAL_STRING("e8 ok hold=off held=0 periods=1", exchange("e8 health.status"));
    /* Spaces around the argument are no part of it. */
    expect_timed_ok("e9 health.hold  on ", "e9 ok hold=on");
}

/* The handlers copy the argument into a buffer of 8 characters (ARG_CHARS in posix_job.c)
 * with its terminating zero, so 7 characters are the most that fit; 8 have to be refused
 * before the copy. No mode name is that long, so an argument of 8 characters is refused either
 * way, and the reply cannot show a copy that writes its zero one byte past the buffer: the
 * AddressSanitizer build (scripts/test-unit.sh asan, run by CI) reports that write. */
static void test_an_argument_of_7_or_8_characters_is_refused_and_changes_nothing(void)
{
    TEST_ASSERT_EQUAL_STRING("f1 err usage: process.hang on|spin|off",
                             exchange("f1 process.hang spinspi"));
    TEST_ASSERT_EQUAL_STRING("f2 err usage: process.hang on|spin|off",
                             exchange("f2 process.hang spinspin"));
    TEST_ASSERT_EQUAL_STRING("f3 err usage: process.status", exchange("f3 process.status 1234567"));
    TEST_ASSERT_EQUAL_STRING("f4 err usage: process.status",
                             exchange("f4 process.status 12345678"));
    TEST_ASSERT_EQUAL_STRING("f5 err usage: health.hold on|off",
                             exchange("f5 health.hold offoffo"));
    TEST_ASSERT_EQUAL_STRING("f6 err usage: health.hold on|off",
                             exchange("f6 health.hold offoffof"));
    TEST_ASSERT_EQUAL_STRING("f7 err usage: health.status", exchange("f7 health.status 1234567"));
    TEST_ASSERT_EQUAL_STRING("f8 err usage: health.status", exchange("f8 health.status 12345678"));
    TEST_ASSERT_EQUAL_STRING("f9 ok hang=off hung=0 passes=0", exchange("f9 process.status"));
    TEST_ASSERT_EQUAL_STRING("g1 ok hold=off held=0 periods=0", exchange("g1 health.status"));
}

int main(void)
{
    struct sockaddr_in any;
    socklen_t len = sizeof(any);
    int probe;

    UNITY_BEGIN();

    /* Let the kernel pick a free port, then give it to simulation control. */
    probe = socket(AF_INET, SOCK_DGRAM, 0);
    (void)memset(&any, 0, sizeof(any));
    any.sin_family = AF_INET;
    any.sin_addr.s_addr = htonl(INADDR_LOOPBACK);

    if ((probe < 0) || (bind(probe, (const struct sockaddr *)&any, sizeof(any)) != 0) ||
        (getsockname(probe, (struct sockaddr *)&any, &len) != 0)) {
        (void)printf("cannot find a free port\n");
        return 1;
    }

    s_port = ntohs(any.sin_port);
    (void)close(probe);

    if (!posix_sim_open(s_port, s_error, sizeof(s_error))) {
        (void)printf("%s\n", s_error);
        return 1;
    }

    s_client = socket(AF_INET, SOCK_DGRAM, 0);

    RUN_TEST(test_a_pass_without_a_hang_ends_at_once_and_is_counted);
    RUN_TEST(test_a_blocking_hang_holds_the_pass_through_the_wait_function);
    RUN_TEST(test_a_spinning_hang_holds_the_pass_without_the_wait_function);
    RUN_TEST(test_a_wrong_command_is_refused_and_changes_nothing);
    RUN_TEST(test_the_verdicts_are_held_from_on_to_off_and_every_period_is_counted);
    RUN_TEST(test_a_wrong_health_command_is_refused_and_changes_nothing);
    RUN_TEST(test_an_argument_of_7_or_8_characters_is_refused_and_changes_nothing);

    (void)close(s_client);
    posix_sim_close();
    return UNITY_END();
}
