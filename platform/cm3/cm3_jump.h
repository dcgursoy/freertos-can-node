/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The bootloader's switch to an image (docs/target.md, Boot and jump, step 10): the machine as a
 * reset leaves it, but VTOR, the main stack pointer and an armed watchdog. In this order:
 *
 *   1. cpsid i: nothing interrupts the switch;
 *   2. SysTick off (CSR, RVR, CVR 0), timer 0 off (CTRL, RELOAD, VALUE 0, its flag cleared), UART0
 *      and UART1 off (CTRL, BAUDDIV 0): their reset values;
 *   3. every NVIC line disabled and un-pended (ICER0, ICPR0 = 0xFFFFFFFF), PendSV and SysTick
 *      un-pended (ICSR PENDSVCLR | PENDSTCLR);
 *   4. the watchdog armed for the image's start: unlock, LOAD = 2 s at 25 MHz, INTEN | RESEN,
 *      lock (cm3_wdg.h). An image that hangs before it starts the watchdog itself is reset;
 *   5. VTOR = the image's table; dsb; isb;
 *   6. in one asm block, so that no compiled code runs on the old stack after it is given up:
 *      msr msp, <word 0>; isb; cpsie i; bx <word 1>. The image starts with PRIMASK 0, as from a
 *      reset, in Thread mode on the main stack (CONTROL 0: the bootloader never changes it).
 *
 * The caller has checked the table (bootimg_entry.h) and written the hand-off; its UART output
 * must have left (cm3_uart_drain()).
 */
#ifndef FCN_CM3_JUMP_H
#define FCN_CM3_JUMP_H

#include <stdint.h>

/** Switch to the image whose vector table is at CPU address `table`, with initial main stack
 *  pointer `stack` and reset handler `reset` (Thumb bit set), as above. Does not return. */
_Noreturn void cm3_jump(uint32_t table, uint32_t stack, uint32_t reset);

#endif /* FCN_CM3_JUMP_H */
