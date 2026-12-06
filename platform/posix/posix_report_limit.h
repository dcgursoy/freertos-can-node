/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The rate limit of a log line that a repeating failure writes: the CAN transport's (posix_can.c,
 * docs/can-simulation.md, When the transport fails). The first failure is reported at once; after
 * a report the next waits until the interval has passed, and then carries the number of failures
 * since the last report, its own included. A failure that comes after a quiet spell longer than
 * the interval is therefore reported at once, with the ones held back before it.
 *
 * A pure function of the times passed in: no clock read, no log written. The caller reads the
 * clock, counts each failure here and writes the line when it is told to, so that
 * tests/platform/test_posix_report_limit.c can play any order of failures without a clock.
 *
 * THREADS. None: one thread counts (posix_can.c: the hardware thread).
 */
#ifndef FCN_POSIX_REPORT_LIMIT_H
#define FCN_POSIX_REPORT_LIMIT_H

#include <stdint.h>

typedef struct {
    uint64_t interval_ns; /* the least time from one report to the next */
    uint64_t next_ns;     /* no report before this time; 0 until the first report */
    uint64_t unreported;  /* failures counted since the last report */
} posix_report_limit_t;

/** Start afresh: the next failure is reported at once. */
void posix_report_limit_init(posix_report_limit_t *limit, uint64_t interval_ns);

/**
 * Count one failure at `now_ns` (CLOCK_MONOTONIC in nanoseconds: never less than the time of the
 * call before). Returns the failures since the last report, this one included, if a report is
 * due now (the caller writes it), or 0 if not (the failure waits for the next report).
 */
uint64_t posix_report_limit_count(posix_report_limit_t *limit, uint64_t now_ns);

#endif /* FCN_POSIX_REPORT_LIMIT_H */
