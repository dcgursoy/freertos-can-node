/* SPDX-License-Identifier: MIT */
/* The planted processing job of the host build ("process.*"): see posix_job.h. */
#include "posix_job.h"

#include <stdatomic.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>

#include "posix_sim.h"

#define HANG_OFF   0U /* a pass ends */
#define HANG_BLOCK 1U /* "on": a pass blocks its task through the wait function */
#define HANG_SPIN  2U /* "spin": a pass keeps the CPU */

/* How long a pass sleeps between two looks at the hang without a wait function, or in spin. */
#define HANG_NAP_NS 1000000L

/* The longest argument the parser keeps: longer than every mode's name. */
#define ARG_CHARS 8U

static const char *const HANG_NAMES[] = {"off", "on", "spin"};

_Static_assert((sizeof(HANG_NAMES) / sizeof(HANG_NAMES[0])) == (HANG_SPIN + 1U),
               "one name per hang mode");

static _Atomic uint32_t s_hang;   /* HANG_OFF, HANG_BLOCK or HANG_SPIN */
static _Atomic uint64_t s_hung;   /* passes that had to wait for a hang to end */
static _Atomic uint64_t s_passes; /* passes that reached posix_job_end() */
static posix_job_wait_fn s_wait;  /* set before the threads run; NULL: sleep */

static void nap(void)
{
    const struct timespec pause = {0, HANG_NAP_NS};

    (void)nanosleep(&pause, NULL);
}

void posix_job_end(void)
{
    uint32_t mode = atomic_load(&s_hang);

    (void)atomic_fetch_add(&s_passes, 1U);

    if (mode != HANG_OFF) {
        (void)atomic_fetch_add(&s_hung, 1U);

        while (mode != HANG_OFF) {
            if ((mode == HANG_BLOCK) && (s_wait != NULL)) {
                s_wait();
            } else {
                nap();
            }

            mode = atomic_load(&s_hang);
        }
    }
}

/* CLOCK_MONOTONIC, the clock of plat_time_ns(): the time a command took effect. */
static unsigned long long now_ns(void)
{
    struct timespec ts;

    (void)clock_gettime(CLOCK_MONOTONIC, &ts);
    return ((unsigned long long)ts.tv_sec * 1000000000ULL) + (unsigned long long)ts.tv_nsec;
}

/* The arguments without the spaces around them, in `out`; false if they do not fit. */
static bool trimmed(const char *args, char out[ARG_CHARS])
{
    const char *start = args;
    size_t length;

    while (*start == ' ') {
        start++;
    }

    length = strlen(start);

    while ((length > 0U) && (start[length - 1U] == ' ')) {
        length--;
    }

    if (length >= ARG_CHARS) {
        return false;
    }

    (void)memcpy(out, start, length);
    out[length] = '\0';
    return true;
}

/* Commands under "process.": status | hang on|spin|off. Runs in the thread that serves
 * simulation control. */
static bool sim_process_handler(const char *verb, const char *args, char *reply, size_t reply_len)
{
    char arg[ARG_CHARS];
    const bool fits = trimmed(args, arg);

    if (strcmp(verb, "status") == 0) {
        if (!fits || (arg[0] != '\0')) {
            (void)snprintf(reply, reply_len, "usage: process.status");
            return false;
        }

        const uint32_t hang = atomic_load(&s_hang);

        (void)snprintf(reply, reply_len, "hang=%s hung=%llu passes=%llu",
                       HANG_NAMES[(hang <= HANG_SPIN) ? hang : HANG_OFF],
                       (unsigned long long)atomic_load(&s_hung),
                       (unsigned long long)atomic_load(&s_passes));
        return true;
    }

    if (strcmp(verb, "hang") == 0) {
        uint32_t mode = HANG_SPIN + 1U;

        for (uint32_t m = 0U; (m <= HANG_SPIN) && fits; m++) {
            if (strcmp(arg, HANG_NAMES[m]) == 0) {
                mode = m;
            }
        }

        if (mode > HANG_SPIN) {
            (void)snprintf(reply, reply_len, "usage: process.hang on|spin|off");
            return false;
        }

        atomic_store(&s_hang, mode);
        (void)snprintf(reply, reply_len, "hang=%s t_ns=%llu", HANG_NAMES[mode], now_ns());
        return true;
    }

    (void)snprintf(reply, reply_len, "unknown command 'process.%s'", verb);
    return false;
}

void posix_job_start(void)
{
    atomic_store(&s_hang, HANG_OFF);
    atomic_store(&s_hung, 0U);
    atomic_store(&s_passes, 0U);
    posix_sim_register("process.", sim_process_handler);
}

void posix_job_set_wait(posix_job_wait_fn wait)
{
    s_wait = wait;
}
