/* SPDX-License-Identifier: MIT */
/**
 * @file
 * Entry point of the application: creates the tasks and their queues.
 */
#ifndef FCN_APP_H
#define FCN_APP_H

#include <stdbool.h>
#include <stdint.h>

#include "node_stats.h"

typedef struct {
    /** Stop by itself after this many seconds of tick time; 0 runs until shutdown is
     *  requested. Used by tests and measurement scripts. */
    uint32_t run_seconds;
    /** The healthy health periods in a row after which a trial confirms itself
     *  (update_init()); 0 for the product's window of UPDATE_CONFIRM_AFTER_S seconds. A test
     *  hook the product does not have (the host's --confirm-periods). */
    uint32_t confirm_periods;
    /** Called by the processing task at the end of every pass, after the pass's work (its
     *  frames, or its timeout verdict) and before its alive indication; NULL calls nothing. A
     *  test hook the product does not have: the host's node sets it so that simulation control
     *  can plant a processing job that does not end ("process.hang",
     *  platform/posix/posix_job.h). */
    void (*end_of_processing_pass)(void);
    /** Asked by the health task in every period before it works in the processing task's
     *  verdicts; true leaves them all in their queue for this period. NULL takes them. A test
     *  hook the product does not have: the host's node sets it so that simulation control can
     *  fill the queue while the health task runs on and kicks ("health.hold",
     *  platform/posix/posix_job.h). A held period still carries out a clear request, but not
     *  in order with the verdicts it leaves: those carry the older count, so the evidence of a
     *  sample from before the request counts after it (run_faults()). A test must not combine
     *  the hold with a clear. */
    bool (*verdicts_held)(void);
} app_config_t;

/** Create all tasks and queues. Call once, before the scheduler starts. */
void app_start(const app_config_t *config);

/** Statistics captured by the health task just before it ended the scheduler. */
const node_stats_t *app_final_stats(void);

#endif /* FCN_APP_H */
