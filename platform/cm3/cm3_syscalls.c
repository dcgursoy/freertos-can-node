/* SPDX-License-Identifier: MIT */
/*
 * The C library's hooks on the Cortex-M3. newlib-nano's vsnprintf() is linked with the code that
 * could grow a buffer with malloc(), which would end in _sbrk(). No program of platform/cm3 has a
 * heap for newlib (the node's memory is FreeRTOS's heap_4 and static objects), so a call is a
 * fault of the program: a FATAL line and a reset with PLAT_RESET_MALLOC_FAILED. That newlib's heap
 * stays unused is then not an assumption: a program that used it would not run on.
 *
 * As on every fatal path, interrupts are masked first and what the program logged before is
 * flushed (cm3_fatal_flush()) before the FATAL line: otherwise the earlier lines would come out
 * after it, and the log ring's drain could put its bytes into the middle of it.
 */
#include <stddef.h>

#include "cm3_cpu.h"
#include "cm3_regs.h"
#include "cm3_reset.h"
#include "cm3_uart.h"
#include "platform.h"

void *_sbrk(ptrdiff_t increment);

void *_sbrk(ptrdiff_t increment)
{
    (void)increment;
    (void)cm3_irq_save();
    cm3_fatal_flush();
    cm3_uart_puts(UART0_BASE,
                  "FATAL _sbrk: newlib asked for heap memory, which no program here has\n");
    plat_reset(PLAT_RESET_MALLOC_FAILED);
}
