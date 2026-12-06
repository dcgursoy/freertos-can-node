/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The start of every program of platform/cm3 (cm3_startup.c): the vector table and the reset
 * handler, shared by the bootloader (linked with ld/boot.ld at 0x0) and the images (ld/image_a.ld,
 * ld/image_b.ld, at their slot's payload). What a program can ask about its own start.
 *
 * THE RESET HANDLER, before anything else runs: it takes the main stack pointer, PRIMASK and
 * CONTROL as it was entered with (in assembly, before any push), reads VTOR and, if VTOR is not
 * the address of the program's own table, sets it (the bootloader: 0x0, which VTOR is at every
 * reset; an image: its slot's table, where the bootloader's jump has set it already), then copies
 * .data, zeroes .bss, records that entry state (cm3_startup_entry()), paints the main stack below
 * its own frame with CM3_STACK_PAINT, and calls main(). A main() that returns resets the system
 * with PLAT_RESET_IMAGE_FAULT.
 *
 * THE TABLE: 48 words. The main stack's top (the end of RAM, below the retained cell), the
 * reset handler; HardFault, MemManage, BusFault, UsageFault and DebugMonitor to the entry of
 * cm3_exception() (cm3_reset.h: a FATAL line, the reason into the cell, a reset); NMI, SVCall,
 * PendSV, SysTick and the interrupts the board uses to NMI_Handler, SVC_Handler,
 * PendSV_Handler, SysTick_Handler, UART0_TX_Handler, UART1_RX_Handler, UART1_TX_Handler,
 * TIMER0_Handler, TIMER1_Handler (defined by cm3_can.c, and by tests/cm3/rtos_selftest.c, which
 * does not link cm3_can.c) and IRQ31_Handler, each a weak alias of that same entry, which a
 * program replaces by defining the name (cm3_exception() treats NMI as the watchdog's first
 * expiry); every other interrupt to the entry as well, as unexpected. Reserved entries are 0.
 */
#ifndef FCN_CM3_STARTUP_H
#define FCN_CM3_STARTUP_H

#include <stdint.h>

/** The start of RAM, and the address of the retained cell, which ends the RAM programs use
 *  (ld/memory.ld; tests/target/test_link_contract.py checks every ELF against these). */
#define CM3_RAM_START     0x20000000U
#define CM3_RETAINED_ADDR 0x2001FF00U

/** The paint of the main stack, read back for its peak; the value FreeRTOS paints task stacks
 *  with as well (tasks.c, tskSTACK_FILL_BYTE). */
#define CM3_STACK_PAINT 0xA5A5A5A5U

/** The state the program's start was given, as the reset handler found it. */
typedef struct {
    uint32_t vtor;    /**< 0x0 after a reset; in an image the table the bootloader switched to */
    uint32_t msp;     /**< the main stack pointer: word 0 of the table that VTOR named */
    uint32_t primask; /**< 0 after a reset and after the bootloader's jump */
    uint32_t control; /**< 0: Thread mode, privileged, on the main stack */
} cm3_entry_state_t;

/** The entry state of this program. Any context, after the reset handler. */
const cm3_entry_state_t *cm3_startup_entry(void);

/** The main stack's size, and the most of it used so far, in bytes: from the top down to the
 *  lowest word that no longer holds the paint. */
uint32_t cm3_msp_size_bytes(void);
uint32_t cm3_msp_peak_bytes(void);

/** The address this program's vector table is linked at: 0x0 for the bootloader, its slot's
 *  payload (slot + 256 in the flash) for an image. */
uint32_t cm3_vector_table(void);

/** Paint the whole main stack again, from its bottom to its top. Only when nothing lives on it:
 *  in Thread mode on the process stack (a task, once the scheduler runs) with every interrupt
 *  masked, so that no handler is active or can push a frame while the paint is laid
 *  (cm3_stack.h, THE MAIN STACK). */
void cm3_msp_repaint_all(void);

/** The reset handler: the entry of every program (word 1 of its table). */
void Reset_Handler(void);

#endif /* FCN_CM3_STARTUP_H */
