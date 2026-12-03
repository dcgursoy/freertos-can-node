/* SPDX-License-Identifier: MIT */
/*
 * FreeRTOS configuration for the Cortex-M3 of QEMU's Arm MPS2 AN385 board (the GCC/ARM_CM3
 * port, newlib-nano). The application's settings are the host's (config/common); this file adds
 * what the port and the board need.
 *
 *  - Tick. 32 bits wide, which is what the port supports (portmacro.h), and started 20 s before
 *    it wraps, so that every run on the target longer than 20 s crosses the wrap.
 *
 *  - Interrupt priorities. The CMSDK Cortex-M3 implements 3 priority bits (CMSDK_CM3.h), QEMU
 *    8. configMAX_SYSCALL_INTERRUPT_PRIORITY is a multiple of 0x20, so it means the same with
 *    either.
 *
 *  - Run-time counter. It is the platform's microsecond clock, as on the host
 *    (config/common). The platform starts its time base before the scheduler, so the port has
 *    nothing to set up.
 */
#ifndef FREERTOS_CONFIG_H
#define FREERTOS_CONFIG_H

/* The application's settings, shared with the host (config/common). */
#include "FreeRTOSConfig_app.h"

/* --------------------------------------------------------------- the ARM_CM3 port */
#define configCPU_CLOCK_HZ                      25000000UL /* the AN385's SYSCLK, 25 MHz */
#define configUSE_PORT_OPTIMISED_TASK_SELECTION 1          /* CLZ; up to 32 priorities */
#define configTICK_TYPE_WIDTH_IN_BITS           TICK_TYPE_WIDTH_32_BITS
/* 2^32 - 20,000 ticks: the tick count wraps 20 s after the scheduler starts. */
#define configINITIAL_TICK_COUNT (0xFFFFFFFFUL - (20UL * configTICK_RATE_HZ) + 1UL)
/* Every task formats log lines with vsnprintf(); each gets newlib's reentrancy structure of its
 * own (76 bytes a task with nano), so that no task works in another's. */
#define configUSE_NEWLIB_REENTRANT 1
/* The tick hook belongs to the host's locked tick (platform/posix/posix_tick.c). */
#define configUSE_TICK_HOOK 0

/* ------------------------------------------------------------ interrupt priorities */
#define configPRIO_BITS 3
/* PendSV and SysTick at the lowest priority. The port sets them to 0xFF itself (port.c); this
 * is for code that asks. */
#define configKERNEL_INTERRUPT_PRIORITY 0xFFU
/* A critical section sets BASEPRI to this. Interrupts with a priority value from 0xA0 to 0xFF,
 * the less urgent ones, are held off by it and may call the FROM_ISR API; those from 0x00 to
 * 0x80 are never held off and must not call the kernel. Bit 0 is clear, which the port asserts
 * when it finds 8 implemented priority bits, as in QEMU (port.c). */
#define configMAX_SYSCALL_INTERRUPT_PRIORITY 0xA0U

/* ------------------------------------------------------------------- run-time stats */
#define portCONFIGURE_TIMER_FOR_RUN_TIME_STATS()

/* -------------------------------------------------------------- the port's handlers */
/* The port's three exception handlers under the names of the board's vector table
 * (platform/cm3/cm3_startup.c), which holds weak defaults for them: the port defines these
 * names, so its handlers are the ones in the table, and xPortStartScheduler()'s check of the
 * table (configCHECK_HANDLER_INSTALLATION, on by default) compares the same functions. */
#define vPortSVCHandler     SVC_Handler
#define xPortPendSVHandler  PendSV_Handler
#define xPortSysTickHandler SysTick_Handler

#endif /* FREERTOS_CONFIG_H */
