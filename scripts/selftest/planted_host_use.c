/* SPDX-License-Identifier: MIT */
/*
 * Planted host headers and calls for the check of the shared platform code
 * (scripts/static-analysis.sh: platform/common may use neither). Never compiled. The check has to
 * report exactly the lines marked "reported", and none of the others: the C library's memory,
 * integer and format functions are allowed, and so are the project's own headers and names that
 * only contain a forbidden one.
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>   /* reported */
#include <sys/mman.h> /* reported */
#include <pthread.h>  /* reported */
#include <time.h>     /* reported */
#include "retained_cell.h"

static uint64_t planted(char *text, size_t len)
{
    struct timespec now;
    void *block = malloc(16U); /* reported */

    (void)clock_gettime(CLOCK_MONOTONIC, &now); /* reported */
    (void)snprintf(text, len, "%u", 1U);
    (void)memset(text, 0, len);
    (void)fprintf(stderr, "x"); /* reported */
    free(block);                /* reported */
    (void)uptime_of(text);
    return (uint64_t)now.tv_sec;
}
