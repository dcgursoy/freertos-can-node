/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The registers of the Cortex-M3 of QEMU 8.2.2's mps2-an385 that platform/cm3 uses: the
 * system control block, the NVIC, SysTick and the MPU (ARMv7-M), and the CMSDK peripherals of
 * the AN385 at the addresses QEMU's `info mtree` gives (the design's maps, measured): timer 0,
 * UART0 and UART1, the watchdog. Only platform/cm3 includes this file: a register is at a
 * fixed address, which only a conversion of that integer to a pointer can reach (MISRA rules
 * 11.4 and 11.6, deviated for platform/cm3 in docs/misra-deviations.md).
 *
 * Every clock of the board is 25 MHz under QEMU (the CPU, the timers' PCLK, the watchdog's
 * WDOGCLK, the UARTs' PCLK). SysTick's reference clock is 1 MHz, which the port does not use.
 */
#ifndef FCN_CM3_REGS_H
#define FCN_CM3_REGS_H

#include <stdint.h>

/* NOLINTNEXTLINE(performance-no-int-to-ptr): memory-mapped registers */
#define CM3_REG(address) (*(volatile uint32_t *)(address))

/** The clock of the CPU and of every peripheral below, in Hz. */
#define CM3_CLOCK_HZ 25000000U

/* ------------------------------------------------------------------ system control block */
#define SCB_ICSR  CM3_REG(0xE000ED04U)
#define SCB_VTOR  CM3_REG(0xE000ED08U)
#define SCB_AIRCR CM3_REG(0xE000ED0CU)
#define SCB_CCR   CM3_REG(0xE000ED14U)
#define SCB_SHCSR CM3_REG(0xE000ED24U)
#define SCB_CFSR  CM3_REG(0xE000ED28U)
#define SCB_HFSR  CM3_REG(0xE000ED2CU)
#define SCB_MMFAR CM3_REG(0xE000ED34U)
#define SCB_BFAR  CM3_REG(0xE000ED38U)

/* Bits as literals, not (1U << n): MISRA's essential type of 1U is 8 bits wide, and rule 12.2
 * counts a shift by 8 or more as out of range. */
#define ICSR_PENDSTCLR    0x02000000U
#define ICSR_PENDSVCLR    0x08000000U
#define AIRCR_VECTKEY     0x05FA0000U
#define AIRCR_SYSRESETREQ 0x00000004U
#define CCR_DIV_0_TRP     0x00000010U
#define SHCSR_MEMFAULTENA 0x00010000U
#define SHCSR_BUSFAULTENA 0x00020000U
#define SHCSR_USGFAULTENA 0x00040000U

/* ------------------------------------------------------------------------------- the NVIC */
/* 32 external interrupts on the AN385 (ICTR 0): one register of each kind. */
#define NVIC_ISER0 CM3_REG(0xE000E100U)
#define NVIC_ICER0 CM3_REG(0xE000E180U)
#define NVIC_ISPR0 CM3_REG(0xE000E200U)
#define NVIC_ICPR0 CM3_REG(0xE000E280U)

/* ---------------------------------------------------------------------------------- SysTick */
#define SYST_CSR CM3_REG(0xE000E010U)
#define SYST_RVR CM3_REG(0xE000E014U)
#define SYST_CVR CM3_REG(0xE000E018U)

/* ------------------------------------------------------------- CMSDK timer 0 (IRQ 8) */
/* A 32-bit down-counter: it counts from RELOAD to 0, then loads RELOAD again and, with
 * CTRL.IRQEN, sets INTSTATUS. */
#define TIMER0_CTRL      CM3_REG(0x40000000U)
#define TIMER0_VALUE     CM3_REG(0x40000004U)
#define TIMER0_RELOAD    CM3_REG(0x40000008U)
#define TIMER0_INTSTATUS CM3_REG(0x4000000CU) /* read: the wrap is pending; write 1: clear */

#define TIMER_CTRL_ENABLE 0x01U
#define TIMER_CTRL_IRQEN  0x08U
#define TIMER0_IRQ        8U

/* ---------------------------------------------------------------------------- CMSDK UARTs */
#define UART0_BASE 0x40004000U
#define UART1_BASE 0x40005000U

#define UART_DATA(base)    CM3_REG((base) + 0x000U)
#define UART_STATE(base)   CM3_REG((base) + 0x004U)
#define UART_CTRL(base)    CM3_REG((base) + 0x008U)
#define UART_BAUDDIV(base) CM3_REG((base) + 0x010U)

#define UART_STATE_TXFULL 0x01U
#define UART_CTRL_TX_EN   0x01U
/* QEMU's model sends at once, whatever BAUDDIV says, but refuses a value below 16 with a
 * warning. 25 MHz / 115200 rounded down: the divisor a real AN385 would use. */
#define UART_BAUDDIV_115200 217U

/* ------------------------------------------------------------------ CMSDK watchdog (NMI) */
/* A 32-bit down-counter at 25 MHz. When it reaches 0 the first time it raises its interrupt,
 * wired to NMI on the AN385, and loads LOAD again; the second time, with CONTROL.RESEN and the
 * interrupt not cleared, it resets the system. Every register but LOCK ignores writes until
 * LOCK has been written with CM3_WDG_UNLOCK. */
#define WDOG_LOAD    CM3_REG(0x40008000U)
#define WDOG_VALUE   CM3_REG(0x40008004U)
#define WDOG_CONTROL CM3_REG(0x40008008U)
#define WDOG_INTCLR  CM3_REG(0x4000800CU) /* any write: clear the interrupt, reload the count */
#define WDOG_LOCK    CM3_REG(0x40008C00U)

#define WDOG_CONTROL_INTEN 0x01U
#define WDOG_CONTROL_RESEN 0x02U
#define CM3_WDG_UNLOCK     0x1ACCE551U
#define CM3_WDG_LOCK       0U

#endif /* FCN_CM3_REGS_H */
