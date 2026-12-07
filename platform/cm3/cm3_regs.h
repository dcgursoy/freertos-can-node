/* SPDX-License-Identifier: MIT */
/**
 * @file
 * The registers of the Cortex-M3 of QEMU 8.2.2's mps2-an385 that platform/cm3 uses: the
 * system control block, the NVIC, SysTick and the MPU (ARMv7-M), and the CMSDK peripherals of
 * the AN385 at the addresses QEMU's `info mtree` gives (measured): timer 0,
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
/* The same for a register that is accessed a byte at a time (the NVIC's priorities). */
/* NOLINTNEXTLINE(performance-no-int-to-ptr): memory-mapped registers */
#define CM3_REG8(address) (*(volatile uint8_t *)(address))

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
#define ICSR_PENDSVSET    0x10000000U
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
/* The priority of external interrupt n, one byte each: the top 3 bits are implemented on the
 * CMSDK Cortex-M3, all 8 in QEMU. */
#define NVIC_IPR(n) CM3_REG8(0xE000E400U + (uint32_t)(n))

/* The node's interrupts, by priority (lower value, more urgent). Each is a multiple of 0x20 with
 * bit 0 clear: the same with the 3 bits of the CMSDK Cortex-M3 and QEMU's 8.
 * configMAX_SYSCALL_INTERRUPT_PRIORITY (config/cm3/FreeRTOSConfig.h) is 0xA0: timer 0 lies
 * above it, is never held off by a critical section and calls no kernel function; the others
 * lie below it and may call the FROM_ISR API. PendSV and SysTick are 0xFF (the port's). */
#define CM3_PRIO_TIMER0 0x80U /* the time base's wrap count */
#define CM3_PRIO_CAN    0xC0U /* the CAN model: IRQ 31, TIMER1 (IRQ 9), UART1's receive (IRQ 2) */
#define CM3_PRIO_UART   0xE0U /* the console's and the CAN mirror's transmit drains */

/* The bits of the node's interrupts in ISER0, ICER0, ISPR0 and ICPR0 (literals, see above). */
#define NVIC_BIT_UART0_TX 0x00000002U /* IRQ 1 */
#define NVIC_BIT_UART1_RX 0x00000004U /* IRQ 2 */
#define NVIC_BIT_UART1_TX 0x00000008U /* IRQ 3 */
#define NVIC_BIT_TIMER0   0x00000100U /* IRQ 8 */
#define NVIC_BIT_SOFT     0x80000000U /* IRQ 31 */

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

/* --------------------------------------------------------------- CMSDK timer 1 (IRQ 9) */
/* The same timer. The node's CAN controller (cm3_can.c) runs it as one one-shot at CM3_PRIO_CAN,
 * shared by its users: the model's wake-up, and the link's repeated ONLINE until the host
 * answers (cm3_can.h, THE EPOCH). The FreeRTOS self-test (tests/cm3/rtos_selftest.c), which links
 * no CAN controller, takes it as an interrupt that arrives independently of the code it
 * interrupts. */
#define TIMER1_CTRL      CM3_REG(0x40001000U)
#define TIMER1_VALUE     CM3_REG(0x40001004U)
#define TIMER1_RELOAD    CM3_REG(0x40001008U)
#define TIMER1_INTSTATUS CM3_REG(0x4000100CU)
#define TIMER1_IRQ       9U
#define NVIC_BIT_TIMER1  0x00000200U /* IRQ 9 */

/* ---------------------------------------------------------------------------- CMSDK UARTs */
#define UART0_BASE 0x40004000U
#define UART1_BASE 0x40005000U

#define UART_DATA(base)      CM3_REG((base) + 0x000U)
#define UART_STATE(base)     CM3_REG((base) + 0x004U)
#define UART_CTRL(base)      CM3_REG((base) + 0x008U)
#define UART_INTSTATUS(base) CM3_REG((base) + 0x00CU) /* read: pending; write 1: clear */
#define UART_BAUDDIV(base)   CM3_REG((base) + 0x010U)

/* The bits of STATE, CTRL and INTSTATUS: QEMU 8.2.2's FIELD() definitions in
 * hw/char/cmsdk-apb-uart.c (tests/cm3/check_cm3_regs_h.c pins them). */
#define UART_STATE_TXFULL    0x01U
#define UART_STATE_RXFULL    0x02U /* DATA holds a received byte not read yet */
#define UART_STATE_RXOVERRUN 0x08U
#define UART_CTRL_TX_EN      0x01U
#define UART_CTRL_RX_EN      0x02U
#define UART_CTRL_TX_INTEN   0x04U
#define UART_CTRL_RX_INTEN   0x08U
#define UART_INTSTATUS_TX    0x01U
#define UART_INTSTATUS_RX    0x02U
/* The interrupts. QEMU 8.2.2's hw/arm/mps2.c wires UART n's receive interrupt to IRQ 2n and its
 * transmit interrupt to 2n + 1 (uartirq[] = {0, 2, 4, 18, 20}). Its model
 * (hw/char/cmsdk-apb-uart.c) sets INTSTATUS.TX when a byte has been sent with CTRL.TX_INTEN set
 * and holds the line high until INTSTATUS.TX is cleared; enabling TX_INTEN with nothing sent
 * raises nothing, so a writer starts a drain by pending the interrupt itself (ISPR). Receiving
 * is the same level: a byte sets STATE.RXFULL and, with CTRL.RX_INTEN, INTSTATUS.RX, and the
 * line stays high until INTSTATUS.RX is cleared; the model takes the next byte from its
 * character device only once DATA has been read (RXFULL clear), so the reader paces the sender
 * and nothing overruns (cm3_can.c's UART1_RX_Handler says in which order to clear and read). */
#define UART0_TX_IRQ 1U
#define UART1_RX_IRQ 2U
#define UART1_TX_IRQ 3U

/* --------------------------------------------------------------- IRQ 31, software only */
/* No device drives IRQ 31 of the AN385: QEMU 8.2.2's hw/arm/mps2.c connects IRQs 0-5 and 18-21
 * (UARTs), 8 and 9 (timers), 10 (dual timer), 11 and 24 (SPI), 12 (UART overflows), 13
 * (LAN9118) and 22 (ADC SPI), and nothing above 24 for this board (checked in the v8.2.2 tag).
 * The node's CAN controller (cm3_can.c) pends it through ISPR0 for the driver's requests. */
#define CM3_SOFT_IRQ 31U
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
