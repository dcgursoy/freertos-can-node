/* SPDX-License-Identifier: MIT */
/**
 * @file
 * Stack measurement on the Cortex-M3 (plat_task_enter() and plat_stack_report() of platform.h,
 * cm3_stack.c), method A of docs/target.md's The measured figures: measured inside the node.
 *
 * TASKS. A task runs on the stack it was created with, which the kernel fills with 0xA5 when it
 * creates the task (tskSTACK_FILL_BYTE). plat_task_enter() registers the calling task's handle;
 * the report asks the kernel for each one's high-water mark (uxTaskGetStackHighWaterMark(), the
 * words from the low end that still hold the fill) and gives the peak as the configured size
 * less that. The configured size is the stack from its lowest word to the top the kernel
 * recorded (configRECORD_STACK_HIGH_ADDRESS), which the port aligns down to 8 bytes, so up to 4
 * bytes less than the buffer. size_bytes is the same: the task really runs there. start_bytes
 * is 0: a task function is entered at the top of its stack (for IDLE, which registers from its
 * hook, the idle task's own frame above the hook is not found out).
 *
 * THE MAIN STACK (MSP, 4 KiB below the retained cell). main() runs on it before the scheduler,
 * then every handler does: the port reloads MSP from word 0 of the vector table when the first
 * task starts. The reset handler paints it; cm3_stack_scheduler_starts(), called just before
 * vTaskStartScheduler(), records main()'s peak. Once the scheduler runs, the main stack holds
 * nothing between two exceptions: main()'s frames are gone with the reload, and a task runs on
 * its own stack. So the first plat_task_enter() of any task paints the whole main stack again,
 * with every interrupt masked (no handler active, none can start), and the peak read from then
 * on is the handlers' alone. What a handler used before that first call (the SVC that starts the
 * first task, a tick or two) is not counted; the same handlers run again for as long as the node
 * does.
 */
#ifndef FCN_CM3_STACK_H
#define FCN_CM3_STACK_H

#include <stdint.h>

/** The main stack's figures, in bytes. */
typedef struct {
    uint32_t size_bytes;   /**< the main stack's size */
    uint32_t main_peak;    /**< main()'s peak before the scheduler (0 before the call below) */
    uint32_t handler_peak; /**< the handlers' peak since the first plat_task_enter() (0 before) */
} cm3_msp_info_t;

/** Record main()'s peak of the main stack. Call once, from main(), just before
 *  vTaskStartScheduler(). */
void cm3_stack_scheduler_starts(void);

/** The main stack's figures now. Any context. */
void cm3_stack_msp(cm3_msp_info_t *out);

/**
 * Write the stack report on UART0, polled: one line per registered task,
 * "stack <task> peak <n> of <configured> bytes", then
 * "stack MSP peak <n> of <size> bytes (main before the scheduler <m>)". Any context,
 * also with interrupts masked on a fatal path: it calls no blocking function and no C library
 * function.
 */
void cm3_stack_print_report(void);

#endif /* FCN_CM3_STACK_H */
