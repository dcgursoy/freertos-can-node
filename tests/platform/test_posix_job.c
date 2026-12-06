/* SPDX-License-Identifier: MIT */
/*
 * Tests of the planted processing job of the host build (platform/posix/posix_job.c): the
 * replies of the "process." commands, and a pass that does not end while "process.hang" is on
 * or spin, played by a thread of the test as the processing task would make it. The system
 * tests (tests/system/test_faults.py) plant the job in the running node.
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

    (void)close(s_client);
    posix_sim_close();
    return UNITY_END();
}
