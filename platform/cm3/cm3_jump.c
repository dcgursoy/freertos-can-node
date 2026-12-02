/* SPDX-License-Identifier: MIT */
#include "cm3_jump.h"

#include "cm3_cpu.h"
#include "cm3_regs.h"
#include "cm3_wdg.h"

_Noreturn void cm3_jump(uint32_t table, uint32_t stack, uint32_t reset)
{
    /* 1. */
    (void)cm3_irq_save();

    /* 2. the bootloader's peripherals back to their reset values */
    SYST_CSR = 0U;
    SYST_RVR = 0U;
    SYST_CVR = 0U;
    TIMER0_CTRL = 0U;
    TIMER0_RELOAD = 0U;
    TIMER0_VALUE = 0U;
    TIMER0_INTSTATUS = 1U;
    UART_CTRL(UART0_BASE) = 0U;
    UART_BAUDDIV(UART0_BASE) = 0U;
    UART_CTRL(UART1_BASE) = 0U;
    UART_BAUDDIV(UART1_BASE) = 0U;

    /* 3. no interrupt enabled or pending */
    NVIC_ICER0 = 0xFFFFFFFFU;
    NVIC_ICPR0 = 0xFFFFFFFFU;
    SCB_ICSR = ICSR_PENDSVCLR | ICSR_PENDSTCLR;

    /* 4. */
    cm3_wdg_arm(CM3_WDG_JUMP_LOAD);

    /* 5. */
    SCB_VTOR = table;
    cm3_barrier();

    /* 6. */
    __asm__ volatile("msr msp, %0\n"
                     "isb\n"
                     "cpsie i\n"
                     "bx %1\n"
                     :
                     : "r"(stack), "r"(reset)
                     : "memory");
    __builtin_unreachable();
}
