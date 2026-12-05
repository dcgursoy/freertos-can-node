/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The statistics of a run of the host node as JSON (--stats-json, schema "fcn.node_stats/1";
 * docs/architecture.md, Statistics, lists the members).
 *
 * node_main.c gathers, after the orderly stop, what the application, the platform layer and the
 * simulated hardware left, and hands it over in one node_stats_json_input_t; this file only
 * formats it. Kept apart so that a unit test (tests/platform/test_node_stats_json.c) can give
 * the writer every value, zeros, maxima and the parts a run may not have, without a run.
 *
 * Within one schema number, members are only ever added. Every string the input points to is
 * written as it is: none may contain a character that would need escaping in JSON.
 */
#ifndef FCN_NODE_STATS_JSON_H
#define FCN_NODE_STATS_JSON_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "app_tasks.h"
#include "node_stats.h"
#include "platform.h"
#include "posix_flash.h"
#include "posix_platform.h"
#include "posix_retained.h"
#include "posix_trace.h"

/** Everything the statistics show. */
typedef struct {
    const char *version;     /**< FCN_VERSION */
    const char *build_id;    /**< fcn_build_id (build_id.h) */
    const char *kernel;      /**< tskKERNEL_VERSION_NUMBER */
    bool stack_instrumented; /**< a sanitizer adds to every stack frame ("stack_instrumented") */
    uint64_t elapsed_ns;     /**< wall-clock time of the scheduler's run */
    uint32_t tick_rate_hz;   /**< configTICK_RATE_HZ */
    posix_tick_stats_t tick;
    posix_irq_mode_t irq_mode; /**< the mode the run was given (--irq-mode) */
    posix_irq_stats_t irq;
    uint32_t log_lines_dropped;     /**< posix_log_dropped() */
    posix_retained_info_t retained; /**< "reset", and the verdict of "handoff" */
    posix_wdg_stats_t wdg;          /**< "hw_watchdog" */
    bool flash_file;                /**< the run has --flash-file */
    posix_flash_info_t flash;
    posix_can_report_t can;          /**< "can", but for what follows */
    posix_can_stats_t can_host;      /**< "can.pacing", and the FIFOs' counters in "can.driver" */
    const node_stats_t *stats;       /**< app_final_stats() */
    const plat_stack_info_t *stacks; /**< plat_stack_report(); stack_count entries */
    size_t stack_count;
    posix_trace_info_t trace; /**< "trace"; false unless trace.open */
    /** The tasks the trace saw run, by number (posix_trace_task_name()): NULL for a number no
     *  task had. Read only when trace.open. */
    const char *trace_tasks[POSIX_TRACE_MAX_TASKS];
    const app_task_budget_t *task_table; /**< app_task_table(); task_table_count entries */
    size_t task_table_count;
    const char *task_table_description; /**< app_task_table_description() */
} node_stats_json_input_t;

/** Write the statistics of `in` to `file`, from the opening brace to the closing one and its
 *  newline. Write errors are left for the caller to find (ferror(), fclose()). */
void node_stats_json_write(FILE *file, const node_stats_json_input_t *in);

#endif /* FCN_NODE_STATS_JSON_H */
