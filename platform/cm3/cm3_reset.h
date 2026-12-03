/* SPDX-License-Identifier: MIT */
/**
 * @file
 * Resets and the exceptions that end a run on the Cortex-M3 (plat_reset() of platform.h is
 * here). Every path records its reason in the retained cell (cm3_retained.h) and then resets the
 * system through SCB AIRCR.SYSRESETREQ, which QEMU's AN385 implements as a system reset: the
 * bootloader runs again, from 0x0, with RAM kept.
 *
 *   plat_reset(reason)   the first caller wins (interrupts masked from its first instruction,
 *                        a second caller, an NMI say, waits for the reset): the report hook
 *                        (the node's: its log ring flushed, the stack report), a line "reset:
 *                        <REASON>" on UART0, the reason into the cell, SYSRESETREQ.
 *   a fault              HardFault, MemManage, BusFault, UsageFault: a line
 *                        "FATAL <fault>: cfsr .. hfsr .. mmfar .. bfar .. pc .. lr .. sp .."
 *                        with the PC and LR the CPU stacked, PLAT_RESET_IMAGE_FAULT, SYSRESETREQ.
 *   NMI                  the watchdog's first expiry: PLAT_RESET_WATCHDOG into the cell, sealed,
 *                        FIRST, then "FATAL watchdog: ..." with the stacked PC, then
 *                        SYSRESETREQ. Should the handler fail, the watchdog's second expiry
 *                        resets (RESEN) with the reason already written.
 *   any other exception  one no program installed a handler for (cm3_startup.h): "FATAL
 *                        unexpected exception <n>: ...", PLAT_RESET_IMAGE_FAULT, SYSRESETREQ.
 *
 * Every fatal path, the exceptions included, first calls cm3_fatal_flush(), so that the lines
 * logged before the failure come out before its own (the node's log ring can hold up to 4 KiB
 * of them while a UART at 115200 baud catches up). The exception paths print no stack report:
 * it walks the kernel's task list, which the fault may have broken, and a fault inside the
 * handler would lock the CPU up with no reset; the FATAL line and the reset matter more.
 *
 * Beyond that flush, the exception paths use only the stack they run on, the cell and UART0's
 * registers: they work before .data and .bss are set up, so a fault in the reset handler is
 * reported too; the flush checks its own state before it trusts it (cm3_fatal_flush()).
 */
#ifndef FCN_CM3_RESET_H
#define FCN_CM3_RESET_H

#include <stdint.h>

#include "platform.h"

/** Called by plat_reset() before the reason is written, with interrupts masked; NULL: none. */
typedef void (*cm3_reset_report_fn)(plat_reset_reason_t reason);

/** Set the report hook of plat_reset(). */
void cm3_reset_set_report(cm3_reset_report_fn report);

/**
 * The fatal paths' flush: what a program has logged and not yet sent, written polled. Called
 * with interrupts masked, or from the NMI or a fault, before a fatal path writes its own line
 * (plat_reset() reaches it through the node's report hook, cm3_log_panic(); _sbrk() and
 * cm3_exception() call it directly). cm3_startup.c defines it weak and empty: a program without
 * the node's log ring (the bootloader, the test payloads) writes every line polled, so there is
 * nothing to flush. The ring (cm3_log_ring.c) defines it. It may run before .data and .bss are
 * set up (a fault in the reset handler, with RAM as an earlier program left it), so a
 * definition must check its state before it trusts it, and may read only RAM it owns.
 */
void cm3_fatal_flush(void);

/** SYSRESETREQ, and wait for it. Writes nothing into the cell. */
_Noreturn void cm3_system_reset(void);

/** Every exception that ends the run, from the entry in cm3_startup.c: `frame` is the stack the
 *  CPU stacked the exception frame on, `exc_return` the EXC_RETURN it gave. */
_Noreturn void cm3_exception(const uint32_t *frame, uint32_t exc_return);

#endif /* FCN_CM3_RESET_H */
