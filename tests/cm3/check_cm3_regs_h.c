/* SPDX-License-Identifier: MIT */
/* Header check (see tests/headers/CMakeLists.txt): the header below compiles on its own. Every
 * other header of platform/cm3 is the first include of its own .c file, which checks it; this one
 * and cm3_cpu.h have no .c file of their own. */
#include "cm3_regs.h"

/* A translation unit has to declare something, and this also uses the header. */
_Static_assert(CM3_CLOCK_HZ == 25000000U, "the AN385's 25 MHz");

/* UART1's receive side, pinned to QEMU 8.2.2: the bits are hw/char/cmsdk-apb-uart.c's FIELD()
 * definitions (STATE: TXFULL 0, RXFULL 1, TXOVERRUN 2, RXOVERRUN 3; CTRL: TX_EN 0, RX_EN 1,
 * TX_INTEN 2, RX_INTEN 3; INTSTATUS: TX 0, RX 1), the IRQ is hw/arm/mps2.c's uartirq[1] (UART n
 * receives on IRQ 2n). A wrong bit enables nothing or clears the wrong interrupt, silently. */
_Static_assert(UART_STATE_RXFULL == 0x02U, "STATE.RXFULL is bit 1");
_Static_assert(UART_STATE_RXOVERRUN == 0x08U, "STATE.RXOVERRUN is bit 3");
_Static_assert(UART_CTRL_RX_EN == 0x02U, "CTRL.RX_EN is bit 1");
_Static_assert(UART_CTRL_RX_INTEN == 0x08U, "CTRL.RX_INTEN is bit 3");
_Static_assert(UART_INTSTATUS_RX == 0x02U, "INTSTATUS.RX is bit 1");
_Static_assert(UART1_RX_IRQ == 2U, "UART1 receives on IRQ 2");
_Static_assert(NVIC_BIT_UART1_RX == (1UL << UART1_RX_IRQ), "IRQ 2's bit in ISER0 and the rest");
