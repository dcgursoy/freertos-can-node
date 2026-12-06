/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The planted jobs of the host build: simulation control commands ("process.*") that make the
 * processing task's job hang, for the system tests of what docs/architecture.md says about the
 * heartbeat and the watchdogs when a processing job does not end; and commands ("health.*")
 * that make the health task leave the processing task's verdicts in their queue, for the
 * system test of what docs/faults.md says about a full queue of verdicts.
 *
 * Unlike the other commands of simulation control (posix_sim.h), these act on the application,
 * not on a model of the hardware: a bench cannot make firmware loop or fall behind. The
 * application calls posix_job_end() at the end of every pass of its processing task, and its
 * health task asks posix_job_verdicts_held() before it works in the verdicts, through the hooks
 * of app_config_t that only the host's node sets (node_main.c); a target build leaves the hooks
 * NULL and has none of this.
 *
 * Commands, as those of the sensor model (docs/sensor-model.md):
 *
 *     process.hang on|spin|off   the next pass of the processing task, and every one after it,
 *                                does not end until "off". "on" blocks the task through the
 *                                wait function the node set (posix_job_set_wait(), one tick of
 *                                vTaskDelay), so that every task below it runs on; "spin" keeps
 *                                the CPU as far as the scheduler can tell, so that every task
 *                                below it starves. (On the host the thread sleeps 1 ms between
 *                                its looks at the flag, so that it does not burn a host core;
 *                                the scheduler does not see the sleep.)
 *                                Reply: hang=off|on|spin t_ns=<CLOCK_MONOTONIC>.
 *     process.status             Reply: hang=off|on|spin hung=<passes that had to wait for a
 *                                hang to end> passes=<passes that reached the hook>.
 *     health.hold on|off         from the next period of the health task on, and until "off",
 *                                the period leaves every verdict of the processing task in
 *                                their queue and does all its other work: it supervises and
 *                                kicks, so the queue fills while the node runs on.
 *                                Reply: hold=on|off t_ns=<CLOCK_MONOTONIC>.
 *     health.status              Reply: hold=on|off held=<periods that left the verdicts in
 *                                the queue> periods=<periods that asked the hook>.
 *
 * THREADS. posix_job_end() runs in the processing task, posix_job_verdicts_held() in the health
 * task, the commands in the thread that serves simulation control; they share only atomics.
 * The wait function is written before any of them runs.
 */
#ifndef FCN_POSIX_JOB_H
#define FCN_POSIX_JOB_H

#include <stdbool.h>

/** Start with no hang, no hold and every count at 0, and register the "process." and "health."
 *  commands. Call before the thread that serves simulation control starts
 *  (posix_sim_register()). */
void posix_job_start(void);

/** How a pass waits while the job hangs with "process.hang on": called again and again until
 *  the hang ends. */
typedef void (*posix_job_wait_fn)(void);

/** Set the wait of "process.hang on". NULL, the default, sleeps the thread for 1 ms instead,
 *  which is all a test without a kernel needs. Kept by posix_job_start(). */
void posix_job_set_wait(posix_job_wait_fn wait);

/** The end of a pass of the processing task (app_config_t's hook): counts the pass and, while
 *  "process.hang" is on or spin, does not return. */
void posix_job_end(void);

/** The health task's question before it works in the verdicts (app_config_t's hook): counts the
 *  period and, while "health.hold" is on, counts it as held and returns true. */
bool posix_job_verdicts_held(void);

#endif /* FCN_POSIX_JOB_H */
