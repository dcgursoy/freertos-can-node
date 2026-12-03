/* SPDX-License-Identifier: MIT */
/*
 * FreeRTOS configuration for the POSIX (Linux host) build.
 *
 * Three things differ from what the same file would say on a microcontroller, and they are
 * the reason for most of platform/posix:
 *
 *  - Stacks. The POSIX port runs every task on an ordinary pthread stack and uses the stack
 *    buffer FreeRTOS allocates only to store its per-thread record. The stack sizes (in
 *    config/common and app/) are therefore the sizes intended for the MCU build; on the host
 *    the overflow check and uxTaskGetStackHighWaterMark() cannot see real usage
 *    (platform/posix/posix_stack.c measures it instead). On the MCU build, the Cortex-M3 of
 *    QEMU's AN385 (config/cm3), both see it, and the high-water marks of every task in that
 *    build are measured in results/target.json ("stacks"; docs/target.md).
 *
 *  - Tick. The port's tick comes from a thread, not a hardware timer
 *    (platform/posix/posix_tick.c keeps it locked to the wall clock).
 *
 *  - Run-time counter. The port's own counter is the process CPU time with 10 ms resolution;
 *    portALT_GET_RUN_TIME_COUNTER_VALUE (config/common) replaces it with a monotonic
 *    microsecond clock.
 */
#ifndef FREERTOS_CONFIG_H
#define FREERTOS_CONFIG_H

/* The application's settings, shared with the target (config/common). */
#include "FreeRTOSConfig_app.h"

/* ------------------------------------------------------------------- the POSIX port */
#define configUSE_PORT_OPTIMISED_TASK_SELECTION 0 /* the POSIX port has no CLZ-based selection */
#define configTICK_TYPE_WIDTH_IN_BITS           TICK_TYPE_WIDTH_64_BITS
#define configUSE_NEWLIB_REENTRANT              0
/* posix_tick.c counts the ticks the kernel has taken in the tick hook. */
#define configUSE_TICK_HOOK 1

/* ------------------------------------------------------------- the host's scheduling trace */
/* A host-only trace for the measurements of phase 6 (platform/posix/posix_trace.h). It records
 * only in a node started with --trace-file; otherwise each hook returns after one atomic load.
 * The hooks read the kernel's state and change none of it. The macros expand only inside the
 * kernel's tasks.c, where pxCurrentTCB, pxReadyTasksLists and xTickCount are visible: a task
 * switched out that is in no ready list has blocked; one still in its ready list was preempted
 * or yielded. */
void posix_trace_switched_out(uint32_t task, bool blocked);
void posix_trace_switched_in(uint32_t task, const char *name, uint64_t tick);
void posix_trace_ready(uint32_t task, uint64_t tick);
void posix_trace_delay_until(uint32_t task, uint64_t wake_tick);
#define FCN_TRACE_HOOKS_DECLARED 1 /* posix_trace.h does not declare them again */

#define traceTASK_SWITCHED_OUT()                                                                   \
    posix_trace_switched_out(                                                                      \
        (uint32_t)pxCurrentTCB->uxTCBNumber,                                                       \
        listIS_CONTAINED_WITHIN(&(pxReadyTasksLists[pxCurrentTCB->uxPriority]),                    \
                                &(pxCurrentTCB->xStateListItem)) == pdFALSE)
#define traceTASK_SWITCHED_IN()                                                                    \
    posix_trace_switched_in((uint32_t)pxCurrentTCB->uxTCBNumber, pxCurrentTCB->pcTaskName,         \
                            (uint64_t)xTickCount)
#define traceMOVED_TASK_TO_READY_STATE(pxTCB)                                                      \
    posix_trace_ready((uint32_t)(pxTCB)->uxTCBNumber, (uint64_t)xTickCount)
#define traceTASK_DELAY_UNTIL(xTimeToWake)                                                         \
    posix_trace_delay_until((uint32_t)pxCurrentTCB->uxTCBNumber, (uint64_t)(xTimeToWake))

#endif /* FREERTOS_CONFIG_H */
